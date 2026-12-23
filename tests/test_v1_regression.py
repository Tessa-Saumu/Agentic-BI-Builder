"""v1.0.0 compiler regression: captured fixtures, no data files, no LLM."""
import json

import pytest

from tests.pbir_manifest import (
    BASELINE,
    DATASETS,
    compile_fixture,
    dangling_bindings,
    normalized_tree,
    read_manifest,
)

pytestmark = pytest.mark.parametrize("dataset", DATASETS)


def _expected(dataset):
    return json.loads((BASELINE / f"{dataset}.expected.json").read_text(encoding="utf-8"))


@pytest.fixture
def compiled(dataset, tmp_path):
    return compile_fixture(dataset, tmp_path / "out")


def test_pointers_resolve(dataset, compiled):
    pointers = read_manifest(compiled, dataset)["pointers"]
    assert pointers == _expected(dataset)["pointers"]
    report = compiled / pointers["report"]
    assert (report / pointers["semantic_model"]).resolve().is_dir()


def test_pages_and_visual_bindings(dataset, compiled):
    manifest = read_manifest(compiled, dataset)
    assert manifest["pages"] == _expected(dataset)["pages"]
    assert sum(len(p["visuals"]) for p in manifest["pages"]) == 5
    assert dangling_bindings(manifest) == []


def test_measure_definitions_and_source_metadata(dataset, compiled):
    manifest, expected = read_manifest(compiled, dataset), _expected(dataset)
    assert manifest["measures"] == expected["measures"]
    assert len(manifest["measures"]) == 5
    assert manifest["columns"] == expected["columns"]
    assert manifest["source_file"] == f"{dataset}.csv"


def test_captured_results_passed(dataset):
    captured = json.loads((BASELINE / f"{dataset}.json").read_text(encoding="utf-8"))
    results = captured["query_results"]
    assert len(results) == 5
    assert all(r["status"] == "pass" and r["result_rows"] for r in results)


def test_output_is_stable_after_normalization(dataset, compiled, tmp_path):
    again = compile_fixture(dataset, tmp_path / "again")
    assert normalized_tree(compiled) == normalized_tree(again)


def test_broken_measure_is_detected(dataset, compiled):
    tmdl = compiled / f"{dataset}.SemanticModel" / "definition" / "tables" / "data.tmdl"
    name, dax = next(iter(_expected(dataset)["measures"].items()))
    text = tmdl.read_text(encoding="utf-8")
    assert dax in text
    tmdl.write_text(text.replace(dax, "COUNTROWS('data') + 1", 1), encoding="utf-8")
    assert read_manifest(compiled, dataset)["measures"][name] != dax


@pytest.mark.parametrize("target", ["NoSuchMeasure", "other measure"])
def test_broken_visual_binding_is_detected(dataset, compiled, target):
    expected = _expected(dataset)
    path = sorted(compiled.rglob("visual.json"))[0]
    text = path.read_text(encoding="utf-8")
    bound = next(n for n in expected["measures"] if f'"Property": "{n}"' in text)
    if target == "other measure":
        target = next(n for n in expected["measures"] if n != bound)
    path.write_text(
        text.replace(f'"Property": "{bound}"', f'"Property": "{target}"'), encoding="utf-8"
    )
    manifest = read_manifest(compiled, dataset)
    assert manifest["pages"] != expected["pages"]
    assert bool(dangling_bindings(manifest)) == (target == "NoSuchMeasure")
