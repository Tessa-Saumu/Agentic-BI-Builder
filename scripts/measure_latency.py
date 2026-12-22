"""Time upload, follow-up, comparison and export on synthetic data. No provider calls."""
from __future__ import annotations

import platform
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from exploration.__main__ import build_service
from exploration.contracts import ExportRequest, TransitionRequest
from exploration.heuristics import fallback_proposer
from exploration.test_interpreter import keyword_caller


def sales(rows: int) -> bytes:
    lines = ["order_id,order_date,country,quantity,unit_price"]
    countries = ("United Kingdom", "Germany", "France")
    lines += [f"O{i},2026-{i % 12 + 1:02d}-{i % 28 + 1:02d},{countries[i % 3]},"
              f"{i % 9 + 1},{i % 50 + 1}" for i in range(rows)]
    return ("\n".join(lines) + "\n").encode()


def run(rows: int, root: Path) -> dict[str, float]:
    service = build_service(root, fallback_proposer, keyword_caller)
    timings = {}

    def timed(name, submit):
        start = time.perf_counter()
        job = submit()
        while job.status in ("pending", "running"):
            time.sleep(0.005)
            job = service.job(job.session_id, job.request_id)
        timings[name] = time.perf_counter() - start
        outcome = job.result or {}
        if job.status != "succeeded" or outcome.get("status", "succeeded") != "succeeded" \
                or outcome.get("diagnostics"):
            raise RuntimeError(f"{name} failed: {job.error or outcome}")
        return job

    sid = timed("upload", lambda: service.upload("sales.csv", sales(rows))).session_id
    view = service.session(sid)
    parent = next(n.analysis_id for n in view.analyses if n.title == "Revenue by month")

    def ask(name, message):
        return timed(name, lambda: service.transition(TransitionRequest(
            session_id=sid, parent_analysis_id=parent, message=message, request_id=name,
            expected_revision=service.session(sid).revision)))

    ask("follow-up", "only the UK")
    ask("comparison", "compare United Kingdom with Germany")
    service.set_saved(sid, parent, True)
    timed("export", lambda: service.export(ExportRequest(
        session_id=sid, parent_analysis_id=parent, analysis_ids=(parent,), request_id="x",
        report_title="Latency", expected_revision=service.session(sid).revision)))
    return timings


def main() -> None:
    print(f"Python {platform.python_version()}, {platform.platform()}, {platform.processor()}")
    for rows in (100, 50_000):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            found = run(rows, Path(folder))
        print(rows, {name: round(seconds, 2) for name, seconds in found.items()})


if __name__ == "__main__":
    main()
