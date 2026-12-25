"""Application operations over persisted explorations; no web framework here."""
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Callable

from exploration.contracts import (AnalysisView, ExportRequest, JobRequest, JobStatus,
                                   Node, SessionView, TransitionRequest)
from exploration.errors import NotFound, StaleRevision
from exploration.export import ExportSpec, ExportSpecStore
from exploration.ingestion import IngestionService
from exploration.initial import InitialAnalysisService
from exploration.jobs import JobRunner, NotAvailable
from exploration.relationships import RelationshipModel, decide
from exploration.repository import ExplorationRepository
from exploration.results import ResultStore
from exploration.settings import Limits
from exploration.timing import stage
from exploration.visualization import from_ref

Handler = Callable[[JobRequest], dict]
INTERRUPTED = "Interrupted by an application restart."
log = logging.getLogger(__name__)


def _unavailable(name: str) -> Handler:
    def handler(request: JobRequest) -> dict:
        raise NotAvailable(f"{name} is not available yet.")
    return handler


class ExplorationService:
    def __init__(self, repository: ExplorationRepository, ingestion: IngestionService,
                 initial: InitialAnalysisService, results: ResultStore, jobs: JobRunner,
                 transition: Handler | None = None, export: Callable | None = None,
                 limits: Limits = Limits(), specs: ExportSpecStore | None = None,
                 download: Callable[[str], Path] | None = None):
        self._download = download
        self._repository = repository
        self._ingestion = ingestion
        self._initial = initial
        self._results = results
        self._jobs = jobs
        self._transition = transition or _unavailable("Conversational analysis")
        self._export = export or (lambda request: lambda: _unavailable("Export")(request))
        self._specs = specs
        self.limits = limits

    def recover(self) -> int:
        """Fail runs left active by a previous process and drop its staged results."""
        failed = 0
        for session_id in self._repository.list_sessions():
            try:
                failed += self._repository.fail_interrupted(session_id, INTERRUPTED)
                analyses = self._repository.get_session(session_id).analyses
                self._results.prune(session_id, {a.result.result_id for a in analyses})
            except Exception as exc:  # one unreadable session must not stop the others
                log.warning("could not recover session %s: %s", session_id,
                            type(exc).__name__)
        return failed

    def upload(self, filename: str, content: bytes, more=()) -> JobStatus:
        """Create a session and its initial analyses in the background."""
        session_id = uuid.uuid4().hex

        def work() -> dict:
            with stage("ingest"):
                self._ingestion.ingest(session_id, filename, content, more)
            with stage("analyse"):
                outcome = self._initial.generate(session_id)
            explanation = outcome.explanation
            if explanation and explanation.startswith("No analyses could be proposed"):
                explanation = "No analyses could be proposed."  # provider text stays private
            return {"analysis_ids": [a.analysis_id for a in outcome.analyses],
                    "explanation": explanation}

        return self._jobs.submit(session_id, "upload", filename, work)

    def relationships(self, session_id: str) -> RelationshipModel | None:
        return self._repository.get_relationship_model(session_id)

    def decide_relationship(self, session_id: str, relationship_id: str, status: str,
                            expected_version: int) -> RelationshipModel:
        """Store a new model version; earlier analyses keep the version they recorded."""
        model = self._repository.get_relationship_model(session_id)
        if model is None:
            raise NotFound("this dataset has one table and no relationships")
        if model.version != expected_version:
            raise StaleRevision(f"relationship model is at version {model.version}")
        try:
            updated = decide(model, relationship_id, status)
        except KeyError:
            raise NotFound(f"no relationship {relationship_id!r}") from None
        self._repository.add_relationship_model(session_id, updated)
        return updated

    def job(self, session_id: str, request_id: str) -> JobStatus:
        return self._jobs.get(session_id, request_id)

    def session(self, session_id: str) -> SessionView:
        session = self._repository.get_session(session_id)
        return SessionView(
            session_id=session_id, revision=session.revision,
            current_analysis_id=session.current_analysis_id,
            analyses=tuple(_node(session, a) for a in session.analyses))

    def initial_analyses(self, session_id: str) -> tuple[Node, ...]:
        return tuple(n for n in self.session(session_id).analyses if n.parent_id is None)

    def analysis(self, session_id: str, analysis_id: str, offset: int = 0,
                 limit: int = 500) -> AnalysisView:
        analysis = self._repository.get_analysis(session_id, analysis_id)
        session = self._repository.get_session(session_id)
        rows = self._results.page(session_id, analysis.result, session.dataset, offset, limit)
        lineage, parent = [], analysis.parent_id
        while parent is not None:
            lineage.append({"analysis_id": parent, "title": session.meta[parent].title})
            parent = self._repository.get_analysis(session_id, parent).parent_id
        fields = analysis.model_dump(mode="json", include={
            "question", "metrics", "filters", "dimensions", "sorts", "comparison", "query",
            "tool_runs"})
        tables = _tables_read(analysis, session.dataset)
        return AnalysisView(
            node=_node(session, analysis),
            spec=from_ref(analysis.visualization).model_dump(mode="json"),
            columns=tuple(c.name for c in analysis.result.columns), rows=rows,
            offset=offset, total_rows=analysis.result.row_count,
            details={**fields, "source_tables": tables, "lineage": lineage})

    def select(self, session_id: str, analysis_id: str,
               expected_revision: int) -> SessionView:
        self._repository.select(session_id, analysis_id, expected_revision=expected_revision)
        return self.session(session_id)

    def rename(self, session_id: str, analysis_id: str, title: str) -> SessionView:
        self._repository.rename(session_id, analysis_id, title)
        return self.session(session_id)

    def set_saved(self, session_id: str, analysis_id: str, saved: bool) -> SessionView:
        change = self._repository.pin if saved else self._repository.unpin
        change(session_id, analysis_id)
        return self.session(session_id)

    def transition(self, request: TransitionRequest) -> JobStatus:
        return self._submit(request, self._transition, "transition", ())

    def export(self, request: ExportRequest) -> JobStatus:
        return self._submit(request, self._export, "export", request.analysis_ids)

    def download(self, session_id: str) -> Path:
        self._repository.get_session(session_id)
        if self._download is None:
            raise NotFound("export is not available")
        return self._download(session_id)

    def export_spec(self, session_id: str, spec_id: str) -> ExportSpec:
        self._repository.get_session(session_id)
        if self._specs is None:
            raise NotFound("export is not available")
        return self._specs.load(session_id, spec_id)

    def _submit(self, request: JobRequest, handler: Handler, kind: str,
                extra_ids: tuple[str, ...]) -> JobStatus:
        session_id = request.session_id
        revision = self._repository.get_session(session_id).revision
        for analysis_id in (request.parent_analysis_id, *extra_ids):
            self._repository.get_analysis(session_id, analysis_id)
        # A retry returns its job even after the session moved on.
        if request.expected_revision != revision \
                and not self._jobs.exists(session_id, request.request_id) \
                and not (kind == "transition" and self._ran(session_id, request.request_id)):
            raise StaleRevision(f"session is at revision {revision}")
        # Export is frozen here, at submission, not when a worker picks it up.
        work = handler(request) if kind == "export" else lambda: handler(request)
        return self._jobs.submit(session_id, request.request_id, (kind, request), work)

    def _ran(self, session_id: str, request_id: str) -> bool:
        """Whether an earlier process recorded this follow-up."""
        try:
            self._repository.get_run(session_id, request_id)
        except NotFound:
            return False
        return True


def _tables_read(analysis, dataset) -> list[str]:
    """The tables the analysis's query touched, in dataset order."""
    filters = analysis.filters
    if analysis.comparison:
        filters += analysis.comparison.left.filters + analysis.comparison.right.filters
    fields = [d.field for d in analysis.dimensions] + [f.field for f in filters]
    for metric in analysis.metrics:
        for part in ((metric.numerator, metric.denominator)
                     if metric.kind == "ratio" else (metric,)):
            operand = part.expression
            fields += ([operand.field] if operand.kind == "column"
                       else [operand.left, operand.right])
    used = {f.table for f in fields}
    for relationship in analysis.relationship_ids:  # "table.column->table.column"
        used.update(end.partition(".")[0] for end in relationship.split("->"))
    return [t.name for t in dataset.tables if t.name in used]


def _node(session, analysis) -> Node:
    meta = session.meta[analysis.analysis_id]
    return Node(analysis_id=analysis.analysis_id, parent_id=analysis.parent_id,
                title=meta.title, saved=meta.saved, type=analysis.visualization.type)
