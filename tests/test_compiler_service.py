"""Compiler boundary: direct calls, no AgentState or agent graph."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from pbir.compiler import serialiser
from pbir.compiler.service import (
    CompilerError,
    CompilerInput,
    ReportPolicy,
    SourceMetadata,
    build_project,
    compile_project,
    write_project,
)
from pbir.models.column import Column
from pbir.models.measure import Measure
from pbir.models.visual import CHART_TYPE_TO_VISUAL_TYPE, Visual

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tests" / "fixtures" / "v1_baseline"
CHART_TYPES = {v: k for k, v in CHART_TYPE_TO_VISUAL_TYPE.items()}


def baseline_input(dataset="chinook", **changes) -> CompilerInput:
    """Compiler input rebuilt from the captured v1 report semantics."""
    expected = json.loads((BASELINE / f"{dataset}.expected.json").read_text(encoding="utf-8"))
    visuals = []
    for page in expected["pages"]:
        for visual_id, visual in page["visuals"].items():
            refs = dict(r.split(":data.", 1) for r in visual["all_references"])
            visuals.append(Visual(
                visual_id=visual_id, chart_type=CHART_TYPES[visual["type"]],
                title=refs["Measure"], measure_ref=refs["Measure"],
                category_ref=refs.get("Column"),
            ))
    values = dict(
        report_name=dataset,
        source=SourceMetadata(
            path=f"{dataset}.csv",
            columns=[Column(name=n, data_type=t, source_column=n)
                     for n, t in expected["columns"].items()],
        ),
        visuals=visuals,
        measures=[Measure(name=n, expression=e) for n, e in expected["measures"].items()],
    )
    return CompilerInput(**{**values, **changes})


def leftovers(path: Path) -> list[str]:
    return sorted(p.name for p in path.iterdir())


@pytest.mark.parametrize("dataset", ["chinook", "online_retail", "hr_analytics"])
def test_direct_compile_writes_artifacts(dataset, tmp_path):
    result = compile_project(baseline_input(dataset, destination=tmp_path / "out"))
    assert result.ok and all(p.exists() for p in result.artifacts)
    assert len(result.artifacts) == 3 and leftovers(tmp_path) == ["out"]


def test_service_imports_no_agent_code():
    code = ("import sys, pbir.compiler.service; "
            "print([m for m in sys.modules if m.split('.')[0] in ('agent', 'langgraph')])")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_build_and_write_are_separate(tmp_path):
    spec = baseline_input()
    project = build_project(spec)
    assert list(tmp_path.iterdir()) == []
    assert spec.visuals[0].position.x == 0  # input not mutated by layout
    assert all(p.exists() for p in write_project(project, tmp_path))


def test_policy_one_visual_v2_accepts_four_rejects():
    spec = baseline_input()
    one = spec.model_copy(update={"visuals": spec.visuals[:1]})
    assert len(build_project(one).pages) == 1
    with pytest.raises(CompilerError, match="at least 4"):
        build_project(one.model_copy(update={"policy": ReportPolicy(min_visuals=4)}))


def test_empty_selection_rejected():
    result = compile_project(baseline_input(visuals=[]))
    assert not result.ok and result.diagnostics[0].input == "visuals"


@pytest.mark.parametrize("field,value,where", [
    ("measure_ref", "nope", "visuals[1].measure_ref"),
    ("category_ref", "nope", "visuals[1].category_ref"),
    ("entity", "nope", "visuals[1].entity"),
])
def test_construction_failure_names_the_input(field, value, where, tmp_path):
    spec = baseline_input(destination=tmp_path / "out")
    spec.visuals[1] = spec.visuals[1].model_copy(update={field: value})
    result = compile_project(spec)
    assert [d.input for d in result.diagnostics] == [where]
    assert result.artifacts == [] and result.project is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("changes,where", [
    ({"report_name": "../evil"}, "report_name"),
    ({"source": SourceMetadata(path="", columns=[])}, "source.path"),
])
def test_invalid_source_metadata(changes, where):
    result = compile_project(baseline_input(**changes))
    assert where in [d.input for d in result.diagnostics]


def test_duplicate_measure_rejected():
    spec = baseline_input()
    spec.measures.append(spec.measures[0])
    assert compile_project(spec).diagnostics[0].input == "measures"


def _fail_midway(monkeypatch):
    def broken(*_):
        raise OSError("disk full")
    monkeypatch.setattr(serialiser, "_write_text", broken)


@pytest.mark.parametrize("existing", [False, True])
def test_write_failure_reports_no_artifact(existing, tmp_path, monkeypatch):
    out = tmp_path / "out"
    if existing:
        out.mkdir()
        (out / "keep.txt").write_text("x")
    _fail_midway(monkeypatch)
    result = compile_project(baseline_input(destination=out))
    assert result.diagnostics[0].input == "destination"
    assert "disk full" in result.diagnostics[0].message
    assert result.artifacts == [] and result.project is None
    assert leftovers(tmp_path) == (["out"] if existing else [])
    if existing:
        assert leftovers(out) == ["keep.txt"]


def test_destination_is_a_file(tmp_path):
    out = tmp_path / "out"
    out.write_text("x")
    result = compile_project(baseline_input(destination=out))
    assert result.diagnostics[0].input == "destination" and result.artifacts == []
    assert out.read_text() == "x" and leftovers(tmp_path) == ["out"]


def test_failed_move_restores_previous_output(tmp_path, monkeypatch):
    out = tmp_path / "out"
    first = compile_project(baseline_input(destination=out))
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    real = Path.replace

    def flaky(self, target):
        if self.parent.name == "new" and self.name.endswith(".SemanticModel"):
            raise OSError("locked")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    result = compile_project(baseline_input(destination=out))
    assert first.ok and not result.ok
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before
    assert leftovers(tmp_path) == ["out"]


def test_rewrite_replaces_previous_output(tmp_path):
    for _ in range(2):
        assert compile_project(baseline_input(destination=tmp_path / "out")).ok
    assert leftovers(tmp_path) == ["out"] and len(leftovers(tmp_path / "out")) == 3
