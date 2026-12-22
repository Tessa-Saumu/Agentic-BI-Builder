"""Generate validated root analyses for a freshly ingested dataset.

A candidate becomes a root only once its query ran, its specification validated
and its full result was stored. Everything else is reported, and recorded as a
run, never as an analysis.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Literal

from agent.models import DataProfile
from exploration.errors import ExplorationError
from exploration.execution import execute
from exploration.heuristics import order_column, revenue_columns
from exploration.ingestion import IngestionService, LoadedDataset
from exploration.models import (Analysis, ColumnOperand, Dimension, FieldRef, Metric,
                                ProductOperand, Sort, StateTransition)
from exploration.planner import plan_query
from exploration.proposals import Candidate, Proposer
from exploration.repository import ExplorationRepository
from exploration.results import ResultStore
from exploration.visualization import build_spec, dimension_column, to_ref

PREFIX = "initial-"


@dataclass(frozen=True)
class Rejected:
    title: str
    status: Literal["failed", "unsupported"]
    reason: str
    sql: str | None = None


@dataclass(frozen=True)
class InitialOutcome:
    analyses: tuple[Analysis, ...] = ()
    rejected: tuple[Rejected, ...] = ()
    domain: str | None = None
    explanation: str | None = None  # set when there is no analysis at all


class InitialAnalysisService:
    def __init__(self, proposer: Proposer, repository: ExplorationRepository,
                 ingestion: IngestionService, results: ResultStore, limit: int = 5):
        self._propose = proposer
        self._repository = repository
        self._ingestion = ingestion
        self._results = results
        self._limit = limit

    def generate(self, session_id: str) -> InitialOutcome:
        """Create the roots once; a repeated call returns the stored ones."""
        loaded = self._ingestion.load(session_id)
        stored = tuple(self._repository.get_analysis(session_id, r.analysis_id)
                       for r in self._repository.list_runs(session_id)
                       if r.request_id.startswith(PREFIX) and r.status == "succeeded")
        if stored:
            return InitialOutcome(stored)
        if not loaded.profile.row_count:
            return InitialOutcome(explanation="The dataset has no rows to analyse.")
        try:
            proposal = self._propose(loaded.profile)
        except Exception as exc:  # any provider or parsing failure
            return InitialOutcome(explanation=f"No analyses could be proposed: {exc}")
        analyses, rejected, seen = [], [], set()
        for candidate in proposal.candidates:
            if len(analyses) == self._limit:
                break
            signature = _signature(candidate)
            if signature in seen:
                continue
            seen.add(signature)
            outcome = self._run(session_id, loaded, candidate, PREFIX + signature)
            if isinstance(outcome, Rejected):
                self._record(session_id, outcome)
                rejected.append(outcome)
            else:
                analyses.append(outcome)
        explanation = None
        if not analyses:
            reasons = "; ".join(f"{r.title}: {r.reason}" for r in rejected)
            explanation = ("No initial analysis is possible. "
                           + (reasons or "No candidate was proposed for these columns."))
        return InitialOutcome(tuple(analyses), tuple(rejected),
                              proposal.domain_hypothesis.domain, explanation)

    def _run(self, session_id: str, loaded: LoadedDataset, candidate: Candidate,
             request_id: str) -> Analysis | Rejected:
        sql = None
        try:
            _check_support(loaded.profile, candidate)
            metrics, dimensions, sorts = _contracts(candidate, loaded.dataset.tables[0].name)
            plan = plan_query(loaded.dataset, metrics, dimensions, sorts)
        except ValueError as exc:
            return Rejected(candidate.title, "unsupported", str(exc))
        try:
            sql = plan.query.sql
            rows = execute(loaded.data, plan)
            if all(row[-1] is None for row in rows):
                raise ValueError("the query produced no values")
            spec = build_spec(title=candidate.title, metrics=metrics, dimensions=dimensions,
                              columns=plan.columns, rows=rows, sorts=sorts,
                              chart=candidate.chart)
            reference = self._results.save(session_id, loaded.dataset, sql,
                                           plan.query.params, plan.columns, rows)
            analysis = Analysis(
                analysis_id=uuid.uuid4().hex, session_id=session_id,
                dataset_id=loaded.dataset.dataset_id, dataset_version=loaded.dataset.version,
                metrics=metrics, dimensions=dimensions, sorts=sorts, query=plan.query,
                result=reference, visualization=to_ref(spec),
                relationship_model_version=loaded.dataset.relationship_model_version)
            return self._repository.add_analysis(
                session_id, analysis, candidate.title, request_id=request_id,
                expected_revision=self._repository.get_session(session_id).revision)
        except (ValueError, sqlite3.Error, ExplorationError) as exc:
            return Rejected(candidate.title, "failed", str(exc), sql)

    def _record(self, session_id: str, rejected: Rejected) -> None:
        run = StateTransition(
            transition_id=uuid.uuid4().hex, request_id=f"rejected-{uuid.uuid4().hex}",
            session_id=session_id,
            expected_revision=self._repository.get_session(session_id).revision)
        self._repository.begin_run(session_id, run)
        self._repository.update_run(session_id, run.request_id, rejected.status,
                                    f"{rejected.title}: {rejected.reason}")


def _signature(candidate: Candidate) -> str:
    """Identity of the calculation, ignoring titles and chart choice."""
    parts = candidate.model_dump(exclude={"title", "metric_name", "chart"})
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def _check_support(profile: DataProfile, candidate: Candidate) -> None:
    """Refuse empty columns and names that claim data the dataset does not have."""
    for name in (candidate.column, candidate.times_column, candidate.denominator_column,
                 candidate.dimension):
        if name in profile.columns and profile.columns[name].is_all_null:
            raise ValueError(f"column {name!r} has no values")
    claim = f"{candidate.title} {candidate.metric_name}".lower()
    if re.search(r"\brevenue\b", claim) and not revenue_columns(profile):
        raise ValueError("the dataset has no revenue columns")
    if re.search(r"\borders?\b", claim) and not order_column(profile):
        raise ValueError("the dataset has no order identifier")


def _contracts(candidate: Candidate, table: str):
    def ref(column: str) -> FieldRef:
        return FieldRef(table=table, column=column)

    def operand(column: str, times: str | None):
        if times:
            return ProductOperand(left=ref(column), right=ref(times))
        return ColumnOperand(field=ref(column))

    dimensions = () if candidate.dimension is None else (
        Dimension(field=ref(candidate.dimension), bucket=candidate.bucket),)
    # Single underscores only: "__" marks a comparison cohort in result columns.
    slug = re.sub(r"[^a-z0-9]+", "_", candidate.metric_name.lower()).strip("_") or "value"
    if slug in {dimension_column(d).lower() for d in dimensions}:
        slug += "_value"
    common = {"name": candidate.metric_name, "grain": "row"}
    base = operand(candidate.column, candidate.times_column)
    if candidate.metric == "ratio":
        if not candidate.denominator_column:
            raise ValueError("a ratio needs a denominator column")
        metric = Metric(
            id=slug, kind="ratio", **common,
            numerator=Metric(id="numerator", kind="sum", expression=base, **common),
            denominator=Metric(id="denominator", kind="count_distinct", name="Distinct count",
                               grain="row",
                               expression=operand(candidate.denominator_column, None)))
    else:
        metric = Metric(id=slug, kind=candidate.metric, expression=base, **common)
    sorts = ()
    if dimensions:
        over_time = candidate.chart == "line"
        sorts = (Sort(by=dimensions[0].field if over_time else slug,
                      direction="asc" if over_time else "desc"),)
    return (metric,), dimensions, sorts
