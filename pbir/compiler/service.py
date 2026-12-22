"""Typed compiler boundary: build a PBIP project and write it atomically.

Independent of agent orchestration: no AgentState, LangGraph, profiling or LLM.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from pbir.compiler.layout import group_into_pages, layout_page
from pbir.compiler.serialiser import write_pbip
from pbir.models.column import Column
from pbir.models.common import page_slug
from pbir.models.measure import Measure
from pbir.models.page import Page
from pbir.models.project import PBIRProject
from pbir.models.table import DataTable
from pbir.models.visual import Visual


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceMetadata(_Contract):
    path: str
    table: str = "data"
    columns: list[Column]


class ReportPolicy(_Contract):
    """Acceptance rules. The default (v2) accepts any non-empty, fully bound selection."""

    min_visuals: int = Field(default=1, ge=1)
    strict_bindings: bool = True


class CompilerInput(_Contract):
    report_name: str
    source: SourceMetadata
    visuals: list[Visual]
    measures: list[Measure]
    destination: Path | None = None
    policy: ReportPolicy = Field(default_factory=ReportPolicy)


class Diagnostic(_Contract):
    input: str
    message: str


class CompilerError(Exception):
    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__("; ".join(f"{d.input}: {d.message}" for d in diagnostics))


class CompilerResult(_Contract):
    project: PBIRProject | None = None
    artifacts: list[Path] = Field(default_factory=list)
    diagnostics: list[Diagnostic] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.diagnostics


def _unsafe_name(name: str) -> bool:
    return not name.strip() or name in {".", ".."} or any(c in name for c in '/\\:*?"<>|')


def validate(spec: CompilerInput) -> list[Diagnostic]:
    """Return every problem with the input, each naming the failing field."""
    problems: list[Diagnostic] = []

    def fail(where: str, message: str) -> None:
        problems.append(Diagnostic(input=where, message=message))

    if len(spec.visuals) < spec.policy.min_visuals:
        fail("visuals", f"{len(spec.visuals)} visual(s) supplied, "
                        f"at least {spec.policy.min_visuals} required")
    if not spec.policy.strict_bindings:
        return problems

    for where, name in (("report_name", spec.report_name), ("source.table", spec.source.table)):
        if _unsafe_name(name):
            fail(where, f"{name!r} is not a usable file name")
    if not spec.source.path.strip():
        fail("source.path", "source path is empty")
    columns = [c.name for c in spec.source.columns]
    measures = [m.name for m in spec.measures]
    if not columns:
        fail("source.columns", "no columns supplied")
    for where, names in (("source.columns", columns), ("measures", measures)):
        for name in sorted({n for n in names if names.count(n) > 1}):
            fail(where, f"duplicate name {name!r}")
    for i, visual in enumerate(spec.visuals):
        if visual.measure_ref not in measures:
            fail(f"visuals[{i}].measure_ref", f"unknown measure {visual.measure_ref!r}")
        if visual.category_ref is not None and visual.category_ref not in columns:
            fail(f"visuals[{i}].category_ref", f"unknown column {visual.category_ref!r}")
        if visual.entity != spec.source.table:
            fail(f"visuals[{i}].entity", f"unknown table {visual.entity!r}")
    return problems


def build_project(spec: CompilerInput) -> PBIRProject:
    """Construct the project in memory. Raises CompilerError; writes nothing."""
    problems = validate(spec)
    if problems:
        raise CompilerError(problems)

    visuals = [v.model_copy(deep=True) for v in spec.visuals]
    pages = []
    for i, page_visuals in enumerate(group_into_pages(visuals), start=1):
        layout_page(page_visuals)
        name = page_visuals[0].title if len(page_visuals) == 1 else f"Overview {i}"
        pages.append(Page(page_id=page_slug(name, i), display_name=name, visuals=page_visuals))

    return PBIRProject(
        report_name=spec.report_name,
        pages=pages,
        data_table=DataTable(
            name=spec.source.table,
            columns=spec.source.columns,
            measures=spec.measures,
            source_csv_path=spec.source.path,
        ),
        source_path=spec.source.path,
        source_table=spec.source.table,
    )


def _artifact_names(report_name: str) -> list[str]:
    return [f"{report_name}.pbip", f"{report_name}.Report", f"{report_name}.SemanticModel"]


def _move_into(staging: Path, destination: Path, names: list[str], backup: Path) -> None:
    """Replace each artifact in destination, restoring the previous ones on failure."""
    moved: list[str] = []
    try:
        for name in names:
            if (destination / name).exists():
                (destination / name).replace(backup / name)
            moved.append(name)
            (staging / name).replace(destination / name)
    except OSError:
        for name in moved:
            if (destination / name).exists():
                (destination / name).replace(staging / name)
            if (backup / name).exists():
                (backup / name).replace(destination / name)
        raise


def write_project(project: PBIRProject, destination: Path) -> list[Path]:
    """Write via a temporary sibling directory; a failed write leaves no artifact."""
    destination = Path(destination)
    names = _artifact_names(project.report_name)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".pbip-", dir=destination.parent))
        try:
            staging, backup = work / "new", work / "old"
            write_pbip(project, staging)
            if destination.exists():
                backup.mkdir()
                _move_into(staging, destination, names, backup)
            else:
                staging.replace(destination)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except OSError as error:
        raise CompilerError(
            [Diagnostic(input="destination", message=f"cannot write {destination}: {error}")]
        ) from error
    return [destination / name for name in names]


def compile_project(spec: CompilerInput) -> CompilerResult:
    """Build, then write when a destination is given. Failures report no artifacts."""
    try:
        project = build_project(spec)
        artifacts = write_project(project, spec.destination) if spec.destination else []
    except CompilerError as error:
        return CompilerResult(diagnostics=error.diagnostics)
    return CompilerResult(project=project, artifacts=artifacts)
