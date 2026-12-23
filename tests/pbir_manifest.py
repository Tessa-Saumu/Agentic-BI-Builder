"""Compile captured v1 fixtures and read the semantics of the written PBIP."""
from __future__ import annotations

import json
import re
from pathlib import Path

from agent.models import DataProfile, DomainHypothesis, KPISpec, QueryResult
from agent.state import AgentState
from pbir.compiler.builder import run_pbir_compiler
from pbir.compiler.serialiser import write_pbip

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASELINE = FIXTURES / "v1_baseline"
DATASETS = ("chinook", "online_retail", "hr_analytics")

_GUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SOURCE = re.compile(r'File\.Contents\("([^"]+)"\)')
_MEASURE = re.compile(r"^\tmeasure '?(.+?)'? = (.+)$", re.MULTILINE)
_COLUMN = re.compile(r"^\tcolumn '?(.+?)'?\n\t\tdataType: (\w+)", re.MULTILINE)


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def compile_fixture(dataset: str, out_dir: Path) -> Path:
    """Compile and write one dataset from captured fixtures (no data, no LLM)."""
    captured = _json(BASELINE / f"{dataset}.json")
    kpis = _json(FIXTURES / "kpis" / f"{dataset}_kpis.json")
    state = AgentState(input_path=captured["profile"]["source_path"], output_path=str(out_dir))
    state.data_profile = DataProfile(**captured["profile"])
    state.domain_hypothesis = DomainHypothesis(**kpis["domain_hypothesis"])
    state.kpi_specs = [KPISpec(**kpi) for kpi in kpis["kpi_specs"]]
    state.query_results = [QueryResult(**result) for result in captured["query_results"]]
    state = run_pbir_compiler(state)
    assert state.errors == [], state.errors
    write_pbip(state.pbir_project, out_dir)
    return out_dir


def _bindings(node) -> list[str]:
    """Every Measure/Column reference under a JSON node, as 'Kind:table.name'."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("Measure", "Column"):
                entity = value["Expression"]["SourceRef"]["Entity"]
                found.append(f"{key}:{entity}.{value['Property']}")
            else:
                found += _bindings(value)
    elif isinstance(node, list):
        for item in node:
            found += _bindings(item)
    return found


def read_manifest(out_dir: Path, dataset: str) -> dict:
    """Pointers, pages, visual bindings, measures and source metadata."""
    report = out_dir / f"{dataset}.Report"
    definition = report / "definition"
    tmdl = out_dir / f"{dataset}.SemanticModel" / "definition" / "tables" / "data.tmdl"
    text = tmdl.read_text(encoding="utf-8")
    pages = []
    for page_id in _json(definition / "pages" / "pages.json")["pageOrder"]:
        page_dir = definition / "pages" / page_id
        visuals = {}
        for path in sorted(page_dir.glob("visuals/*/visual.json")):
            visual = _json(path)["visual"]
            visuals[path.parent.name] = {
                "type": visual["visualType"],
                "roles": {
                    role: _bindings(state)
                    for role, state in visual["query"]["queryState"].items()
                },
                "all_references": sorted(set(_bindings(_json(path)))),
            }
        pages.append({"id": page_id, "visuals": visuals})
    source = Path(_SOURCE.search(text).group(1).replace("\\", "/"))
    return {
        "pointers": {
            "report": _json(out_dir / f"{dataset}.pbip")["artifacts"][0]["report"]["path"],
            "semantic_model": _json(report / "definition.pbir")["datasetReference"]["byPath"]["path"],
        },
        "pages": pages,
        "measures": dict(_MEASURE.findall(text)),
        "columns": dict(_COLUMN.findall(text)),
        "source_file": source.name,
    }


def dangling_bindings(manifest: dict) -> list[str]:
    """Visual references that the semantic model does not define."""
    known = {f"Measure:data.{name}" for name in manifest["measures"]}
    known |= {f"Column:data.{name}" for name in manifest["columns"]}
    return [
        ref
        for page in manifest["pages"]
        for visual in page["visuals"].values()
        for ref in visual["all_references"]
        if ref not in known
    ]


def normalized_tree(out_dir: Path) -> dict[str, str]:
    """All written files with GUIDs and the absolute source path masked."""
    tree = {}
    for path in sorted(p for p in out_dir.rglob("*") if p.is_file()):
        text = _GUID.sub("<guid>", path.read_text(encoding="utf-8"))
        tree[path.relative_to(out_dir).as_posix()] = _SOURCE.sub('File.Contents("<source>")', text)
    return tree
