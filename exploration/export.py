"""Frozen export specifications built from an explicit, ordered selection."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Callable

from exploration.contracts import ExportRequest
from exploration.errors import ExplorationError, NotFound, ResultCorrupt, SourceChanged
from exploration.models import Analysis, ExportSelection, Frozen, Id, Versioned
from exploration.paths import session_dir
from exploration.relationships import Relationship
from exploration.repository import ExplorationRepository
from exploration.results import ResultStore
from exploration.visualization import from_ref


class Diagnostic(Frozen):
    analysis_id: str | None
    code: str
    reason: str


class ExportBlocked(ExplorationError):
    """The selection cannot be exported; nothing was frozen or published."""

    def __init__(self, diagnostics: tuple[Diagnostic, ...]):
        super().__init__("; ".join(f"{d.analysis_id}: {d.reason}" for d in diagnostics))
        self.diagnostics = diagnostics


class ExportItem(Frozen):
    title: Id
    analysis: Analysis
    joins: tuple[Relationship, ...] = ()  # as confirmed in the analysis's model version


class ExportSpec(Versioned):
    """Everything a compilation reads; later pin or title changes cannot alter it."""

    session_id: Id
    dataset_id: Id
    dataset_version: int
    source_fingerprint: Id
    report_title: Id
    items: tuple[ExportItem, ...]
    content_hash: str = ""

    def digest(self) -> str:
        payload = self.model_dump(mode="json", exclude={"content_hash"})
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def build_spec(repository: ExplorationRepository, results: ResultStore,
               selection: ExportSelection) -> ExportSpec:
    """Validate every selected analysis and freeze exactly those, in order."""
    session = repository.get_session(selection.session_id)
    dataset = session.dataset
    if (selection.dataset_id, selection.dataset_version) != (dataset.dataset_id, dataset.version):
        raise ExportBlocked(tuple(Diagnostic(
            analysis_id=i, code="stale_dataset", reason="selected for another dataset version")
            for i in selection.analysis_ids))
    analyses = {a.analysis_id: a for a in session.analyses}
    items, problems = [], []
    for analysis_id in selection.analysis_ids:
        analysis = analyses.get(analysis_id)
        problem = _problem(session, results, analysis)
        joins = () if problem else _joins(repository, session.session_id, analysis)
        if joins is None:
            problem = ("missing_relationship",
                       "a relationship it used is not confirmed in its model version")
        if problem:
            problems.append(Diagnostic(analysis_id=analysis_id, code=problem[0],
                                       reason=problem[1]))
        else:
            items.append(ExportItem(title=session.meta[analysis_id].title, analysis=analysis,
                                    joins=joins))
    if problems:
        raise ExportBlocked(tuple(problems))
    spec = ExportSpec(session_id=session.session_id, dataset_id=dataset.dataset_id,
                      dataset_version=dataset.version,
                      source_fingerprint=dataset.source_fingerprint,
                      report_title=selection.report_title, items=tuple(items))
    return spec.model_copy(update={"content_hash": spec.digest()})


def _joins(repository: ExplorationRepository, session_id: str,
           analysis: Analysis) -> tuple[Relationship, ...] | None:
    """The analysis's relationships from its own model version; None if any is missing."""
    if not analysis.relationship_ids:
        return ()
    try:
        model = repository.get_relationship_model(session_id,
                                                  analysis.relationship_model_version)
    except NotFound:
        return None
    confirmed = {r.id: r for r in (model.relationships if model else ())
                 if r.status == "confirmed"}
    if any(i not in confirmed for i in analysis.relationship_ids):
        return None
    return tuple(confirmed[i] for i in analysis.relationship_ids)


def _problem(session, results: ResultStore, analysis: Analysis | None) -> tuple[str, str] | None:
    if analysis is None:
        return "missing_analysis", "not an analysis of this session"
    if not session.meta[analysis.analysis_id].saved:
        return "unsaved", "pin the analysis before exporting it"
    try:
        results.rows(session.session_id, analysis.result, session.dataset)
    except NotFound:
        return "missing_result", "its stored result is missing"
    except ResultCorrupt:
        return "corrupt_result", "its stored result failed verification"
    except SourceChanged:
        return "stale_dataset", "computed from another dataset or source"
    try:
        chart = from_ref(analysis.visualization)
        columns = {c.name for c in analysis.result.columns}
        bound = (*chart.dimensions, *chart.measures, *((chart.series,) if chart.series else ()))
        if not chart.measures and chart.type != "table" or any(
                b.column not in columns for b in bound):
            return "unsupported", "its visual has invalid field bindings"
    except (ValueError, ExplorationError):
        return "unsupported", "its visual specification cannot be exported"
    return None


class ExportSpecStore:
    """Inspectable JSON copies of frozen specifications, named by content hash."""

    def __init__(self, root: str | Path):
        self._root = Path(root)

    def save(self, spec: ExportSpec) -> Path:
        path = self._path(spec.session_id, spec.content_hash)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{uuid.uuid4().hex[:8]}.partial")
        try:
            partial.write_text(spec.model_dump_json(indent=2), encoding="utf-8")
            os.replace(partial, path)
        finally:
            partial.unlink(missing_ok=True)
        return path

    def load(self, session_id: str, content_hash: str) -> ExportSpec:
        try:
            text = self._path(session_id, content_hash).read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise NotFound(f"no export specification {content_hash!r}") from exc
        spec = ExportSpec.model_validate_json(text)
        if spec.digest() != content_hash:
            raise ResultCorrupt("export specification failed its content hash")
        return spec

    def _path(self, session_id: str, content_hash: str) -> Path:
        if not content_hash.isalnum():
            raise NotFound(f"invalid specification id {content_hash!r}")
        # A shortened file name keeps the path within the Windows limit.
        return session_dir(self._root, session_id) / "exports" / f"{content_hash[:24]}.json"


class ExportHandler:
    """Freezes at submission; the returned job works only from the frozen spec."""

    def __init__(self, repository: ExplorationRepository, results: ResultStore,
                 specs: ExportSpecStore, publish: Callable[[ExportSpec], object] | None = None):
        self._publish = publish
        self._repository = repository
        self._results = results
        self._specs = specs

    def __call__(self, request: ExportRequest) -> Callable[[], dict]:
        dataset = self._repository.get_session(request.session_id).dataset
        selection = ExportSelection(
            session_id=request.session_id, dataset_id=dataset.dataset_id,
            dataset_version=dataset.version, analysis_ids=request.analysis_ids,
            report_title=request.report_title)
        try:
            spec = build_spec(self._repository, self._results, selection)
        except ExportBlocked as exc:
            blocked = [d.model_dump() for d in exc.diagnostics]
            return lambda: {"spec_id": None, "diagnostics": blocked}
        try:
            self._specs.save(spec)
        except OSError:  # no paths in the message
            return _write_failed
        return lambda: self.run(spec)

    def run(self, spec: ExportSpec) -> dict:
        if self._publish:
            try:
                self._publish(spec)
            except ExportBlocked as exc:
                return {"spec_id": None, "diagnostics": [d.model_dump() for d in exc.diagnostics]}
            except OSError as exc:  # no paths in the message
                raise ExplorationError("The project could not be written. Try again.") from exc
        return {"spec_id": spec.content_hash, "diagnostics": [],
                "analysis_ids": [i.analysis.analysis_id for i in spec.items]}


def _write_failed() -> dict:
    raise ExplorationError("The project could not be written. Try again.")
