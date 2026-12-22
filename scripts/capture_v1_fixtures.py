"""Capture the v1 baseline fixtures (no LLM). Run from the repo root.

Writes tests/fixtures/v1_baseline/<dataset>.json (profile and executed query
results) and <dataset>.expected.json (compiled report semantics).
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_core import run_demo  # noqa: E402
from tests.pbir_manifest import BASELINE, DATASETS, compile_fixture, read_manifest  # noqa: E402

MAX_ROWS = 5


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def capture(dataset: str, workdir: Path) -> None:
    run = run_demo(dataset, workdir / "live")
    if run.errors or any(r.status != "pass" for r in run.query_results):
        raise SystemExit(f"{dataset}: baseline is broken: {run.errors}")
    profile = run.profile.model_dump(mode="json")
    profile["source_path"] = f"data/raw/{dataset}.csv"
    results = [r.model_dump(mode="json") for r in run.query_results]
    for result in results:
        result["result_rows"] = result["result_rows"][:MAX_ROWS]
    _write(BASELINE / f"{dataset}.json", {"profile": profile, "query_results": results})
    out_dir = compile_fixture(dataset, workdir / "fixture")
    _write(BASELINE / f"{dataset}.expected.json", read_manifest(out_dir, dataset))


if __name__ == "__main__":
    BASELINE.mkdir(parents=True, exist_ok=True)
    for name in DATASETS:
        with tempfile.TemporaryDirectory() as tmp:
            capture(name, Path(tmp))
