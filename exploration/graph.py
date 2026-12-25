"""LangGraph workflow for one follow-up action on a selected analysis.

interpret -> route -> execute -> build_spec -> commit. Everything comes from the
request; the current selection is never re-read. Any stop leaves the parent
untouched and removes the staged result.
"""
from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from exploration.catalog import build_catalog
from exploration.contracts import TransitionRequest
from exploration.errors import Conflict, ExplorationError
from exploration.execution import Repairer, run_query
from exploration.ingestion import IngestionService
from exploration.intent import AnalysisPlan, Caller, interpret, llm_caller
from exploration.models import Analysis, ResultReference, StateTransition
from exploration.planner import plan_query
from exploration.repository import ACTIVE, ExplorationRepository
from exploration.timing import stage
from exploration.results import ResultStore
from exploration.tools import run_comparison, run_mode, unsupported_reason
from exploration.visualization import build_spec, to_ref

UNCHANGED_BY_CHART = ("metrics", "filters", "dimensions", "sorts", "limit", "mode",
                      "comparison")


class RunState(TypedDict, total=False):
    request: TransitionRequest
    run_id: str
    parent: Analysis
    dataset_version: int
    loaded: Any
    relationships: Any  # the model version valid when the run started
    joins: dict  # relationship fields of the child
    plan: AnalysisPlan
    query: Any
    reference: ResultReference
    columns: tuple
    rows: tuple
    staged: bool  # this run wrote the result file
    spec: Any
    runs: tuple
    status: str
    message: str
    analysis_id: str


class ExplorationGraph:
    """The transition handler of `ExplorationService`."""

    def __init__(self, repository: ExplorationRepository, ingestion: IngestionService,
                 results: ResultStore, caller: Caller = llm_caller,
                 repair: Repairer | None = None):
        self._repository = repository
        self._ingestion = ingestion
        self._results = results
        self._caller = caller
        self._repair = repair
        self._graph = self._build()

    def __call__(self, request: TransitionRequest) -> dict:
        run = self._repository.begin_run(request.session_id, StateTransition(
            transition_id=uuid.uuid4().hex, request_id=request.request_id,
            session_id=request.session_id, parent_id=request.parent_analysis_id,
            expected_revision=request.expected_revision, status="running"))
        if run.parent_id != request.parent_analysis_id:
            raise Conflict(f"request {request.request_id!r} was used with another parent")
        if run.status not in ACTIVE:
            return _outcome(run.status, run.analysis_id, run.message)
        state: RunState = {"request": request, "run_id": run.transition_id}
        try:
            for state in self._graph.stream(state, stream_mode="values"):
                pass
        except Exception as exc:
            self._discard(state)
            message = str(exc) if isinstance(exc, (ExplorationError, ValueError)) \
                else "The operation failed. Try again."
            self._end(request, "failed", message)
            raise
        return _outcome(state["status"], state.get("analysis_id"), state.get("message"))

    def _build(self):
        graph = StateGraph(RunState)
        steps = ("interpret", "route", "execute", "specify", "commit")
        for name in steps:
            graph.add_node(name, _timed(name, getattr(self, "_" + name)))
        graph.add_edge(START, steps[0])
        for name, following in zip(steps, steps[1:]):
            graph.add_conditional_edges(
                name, lambda s, to=following: END if s.get("status") else to,
                [following, END])
        graph.add_edge(steps[-1], END)
        return graph.compile()

    def _interpret(self, state: RunState) -> dict:
        request = state["request"]
        parent = self._repository.get_analysis(request.session_id, request.parent_analysis_id)
        loaded = self._ingestion.load(request.session_id)
        if (parent.dataset_id, parent.dataset_version) != (
                loaded.dataset.dataset_id, loaded.dataset.version):
            raise Conflict("the selected analysis belongs to another dataset version")
        catalog = build_catalog(loaded.profile, loaded.dataset.tables[0].name)
        model = self._repository.get_relationship_model(request.session_id)
        outcome = interpret(request.message, parent, loaded.dataset, catalog, loaded.data,
                            self._caller, model)
        found = {"parent": parent, "loaded": loaded, "relationships": model,
                 "dataset_version": parent.dataset_version}
        if isinstance(outcome, AnalysisPlan):
            return {**found, "plan": outcome}
        status = type(outcome).__name__.lower()  # clarification or unsupported
        return {**found, **self._end(request, status, outcome.message)}

    def _route(self, state: RunState) -> dict:
        reason = unsupported_reason(state["plan"], state["loaded"].dataset)
        if reason:
            return self._end(state["request"], "unsupported", reason)
        plan = state["plan"]
        if plan.mode.kind != "none" or plan.comparison:  # key order, complete data
            return {"plan": replace(state["plan"], sorts=(), limit=None)}
        if plan.chart == "line" and any(  # a line runs along its x axis
                isinstance(s.by, str) or (s.by == plan.dimensions[0].field
                                          and s.direction == "desc") for s in plan.sorts):
            return {"plan": replace(plan, sorts=())}
        return {}

    def _execute(self, state: RunState) -> dict:
        request, parent, plan = state["request"], state["parent"], state["plan"]
        dataset = state["loaded"].dataset
        if all(getattr(plan, f) == getattr(parent, f) for f in UNCHANGED_BY_CHART):
            rows = self._results.rows(request.session_id, parent.result, dataset)
            return {"query": parent.query, "reference": parent.result,
                    "columns": parent.result.columns, "rows": rows, "staged": False,
                    "runs": parent.tool_runs, "joins": {
                        "relationship_ids": parent.relationship_ids,
                        "relationship_model_version": parent.relationship_model_version}}
        data = state["loaded"].data
        if plan.comparison is not None:
            return self._compare(state)
        planned = plan_query(dataset, plan.metrics, plan.dimensions, plan.sorts,
                             plan.filters, plan.limit, state["relationships"])
        result = run_query(data, self._results, request.session_id, dataset,
                           planned, self._repair)
        found = {"query": result.query, "reference": result.reference,
                 "columns": planned.columns, "rows": result.rows, "staged": True,
                 "runs": (), "joins": _joins(state, planned)}
        if result.empty or all(v is None for row in result.rows
                               for v in row[len(plan.dimensions):]):
            self._discard(found | {"request": request})
            return self._end(request, "failed", "No data matches that request.")
        return found

    def _compare(self, state: RunState) -> dict:
        request, plan = state["request"], state["plan"]
        session, dataset = request.session_id, state["loaded"].dataset

        def execute(planned):
            result = run_query(state["loaded"].data, self._results, session, dataset,
                               planned, self._repair)
            self._results.delete(session, result.reference)  # only the wide result stays
            return result

        planned, rows, run = run_comparison(plan, dataset, execute,
                                            state["relationships"])
        values = len(plan.dimensions)
        if all(v is None for row in rows for v in row[values:values + 2]):
            return self._end(request, "failed", "No data matches that request.")
        reference = self._results.save(session, dataset, planned.query.sql,
                                       planned.query.params, planned.columns, rows)
        return {"query": planned.query, "reference": reference, "columns": planned.columns,
                "rows": rows, "staged": True, "runs": (run,),
                "joins": _joins(state, planned)}

    def _specify(self, state: RunState) -> dict:
        plan, runs = state["plan"], state["runs"]
        annotations, statistics = (), ()
        if plan.mode.kind != "none":
            run, annotations, statistics = run_mode(plan, state["columns"], state["rows"],
                                                    state["query"])
            runs = (*(r for r in runs if r.tool == "comparison"), run)
        chart = plan.chart
        if plan.comparison is not None and chart != "table":
            chart = None if plan.dimensions else "table"
        spec = build_spec(title=_title(state["request"]), metrics=plan.metrics,
                          dimensions=plan.dimensions, columns=state["columns"],
                          rows=state["rows"], sorts=plan.sorts, chart=chart,
                          annotations=annotations, statistics=statistics)
        return {"spec": spec, "runs": runs}

    def _commit(self, state: RunState) -> dict:
        request, parent, plan = state["request"], state["parent"], state["plan"]
        analysis = Analysis(
            analysis_id=uuid.uuid4().hex, session_id=request.session_id,
            dataset_id=parent.dataset_id, dataset_version=state["dataset_version"],
            parent_id=request.parent_analysis_id, question=request.message,
            metrics=plan.metrics, filters=plan.filters, dimensions=plan.dimensions,
            sorts=plan.sorts, limit=plan.limit, mode=plan.mode, comparison=plan.comparison,
            tool_runs=state["runs"], query=state["query"], result=state["reference"],
            visualization=to_ref(state["spec"]), **state["joins"])
        stored = self._repository.add_analysis(
            request.session_id, analysis, _title(request),
            request_id=request.request_id, expected_revision=request.expected_revision)
        return {"status": "succeeded", "analysis_id": stored.analysis_id}

    def _end(self, request: TransitionRequest, status: str, message: str) -> dict:
        run = self._repository.get_run(request.session_id, request.request_id)
        if run.status in ACTIVE:
            self._repository.update_run(request.session_id, request.request_id, status, message)
        return {"status": status, "message": message}

    def _discard(self, state: RunState) -> None:
        if state.get("staged"):
            self._results.delete(state["request"].session_id, state["reference"])


def _timed(name: str, step):
    def run(state: RunState) -> dict:
        with stage(name):
            return step(state)
    return run


def _joins(state: RunState, planned) -> dict:
    model = state["relationships"]
    return {"relationship_ids": planned.relationship_ids,
            "relationship_model_version": model.version if model else None}


def _title(request: TransitionRequest) -> str:
    return request.message.strip()[:200] or "Follow-up"


def _outcome(status: str, analysis_id: str | None, message: str | None) -> dict:
    return {"status": status, "analysis_id": analysis_id, "message": message}
