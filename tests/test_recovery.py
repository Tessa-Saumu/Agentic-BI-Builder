"""Fault injection: every failure ends visibly and leaves stored state untouched."""
import logging
import sqlite3

import pytest

from exploration.__main__ import build_service
from exploration.contracts import ExportRequest
from exploration.heuristics import fallback_proposer
from exploration.intent import interpret
from exploration.models import StateTransition
from exploration.test_interpreter import keyword_caller
from tests.test_exploration_graph import App, done

SECRET = "sk-SECRET provider body"


@pytest.fixture
def app(tmp_path):
    app = App(tmp_path)
    app.service.set_saved(app.sid, app.root_id, True)
    assert export(app, "e0").result["spec_id"]
    return app


def export(app, request_id):
    return done(app.service, app.service.export(ExportRequest(
        session_id=app.sid, parent_analysis_id=app.root_id, request_id=request_id,
        analysis_ids=(app.root_id,), report_title="R",
        expected_revision=app.view().revision)))


def snapshot(app):
    every = {p.relative_to(app.root) for p in app.root.rglob("*")
             if p.parent.name == "results" or p.suffix == ".partial"}
    return app.view(), every, app.service.download(app.sid).read_bytes()


def raising(error):
    def fail(*args, **kwargs):
        raise error
    return fail


def provider(error):
    return lambda app, patch: patch.setattr(app.service, "_transition",
                                            app.graph(caller=raising(error)))


def patched(owner, name, error):
    return lambda app, patch: patch.setattr(owner(app), name, raising(error))


FAULTS = {
    "malformed output": provider(ValueError(SECRET)),
    "provider timeout": provider(TimeoutError(SECRET)),
    "rate limit": provider(RuntimeError("429 " + SECRET)),
    "invalid sql": patched(lambda a: a.service._ingestion.load(a.sid).data, "query",
                           sqlite3.OperationalError("syntax error")),
    "tool error": patched(lambda a: __import__("exploration.graph").graph, "build_spec",
                          RuntimeError(SECRET)),
    "missing source": patched(lambda a: a.service._ingestion, "load",
                              FileNotFoundError(SECRET)),
    "interrupted persistence": patched(lambda a: a.repository, "add_analysis",
                                       sqlite3.OperationalError(SECRET)),
    "write failure": patched(lambda a: __import__("exploration.results").results.os,
                             "replace", OSError(SECRET)),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_follow_up_fault_is_terminal_and_changes_nothing(app, monkeypatch, caplog, fault):
    before = snapshot(app)
    caplog.set_level(logging.INFO)
    with monkeypatch.context() as patch:
        FAULTS[fault](app, patch)
        job = app.ask(app.root_id, "only the UK")
    outcome = job.result or {}
    message = job.error.message if job.error else outcome["message"]
    assert job.status == "failed" or outcome["status"] == "clarification"
    assert message and SECRET not in job.model_dump_json() + caplog.text
    assert app.repository.get_run(app.sid, "r1").status in ("failed", "clarification")
    assert snapshot(app) == before
    retry = app.ask(app.root_id, "only the UK")  # fresh state, new request id
    assert retry.result["status"] == "succeeded"


@pytest.mark.parametrize("fault", ["provider timeout", "rate limit"])
def test_provider_outage_offers_a_retry_not_a_rephrase(app, monkeypatch, fault):
    FAULTS[fault](app, monkeypatch)
    job = app.ask(app.root_id, "only the UK")
    assert job.status == "failed"
    assert "provider is unavailable" in job.error.message and "try again" in job.error.message


@pytest.mark.parametrize("target,error", [
    ("exploration.publish.write_curated", RuntimeError(SECRET)),
    ("exploration.publish.write_curated", OSError(SECRET)),
    ("exploration.publish.os.replace", OSError(SECRET))])
def test_export_fault_keeps_the_previous_download(app, monkeypatch, target, error):
    before = snapshot(app)
    with monkeypatch.context() as patch:
        patch.setattr(target, raising(error))
        job = export(app, "e1")
    assert job.status == "failed" and SECRET not in job.model_dump_json()
    assert snapshot(app) == before


def test_missing_result_blocks_export_with_a_reason(app):
    previous = app.service.download(app.sid).read_bytes()
    reference = app.analysis(app.root_id).result
    app.service._results.delete(app.sid, reference)
    assert export(app, "e1").result["diagnostics"][0]["code"] == "missing_result"
    assert app.service.download(app.sid).read_bytes() == previous


def test_restart_fails_the_run_and_removes_only_orphan_results(app):
    session = app.repository.get_session(app.sid)
    reference = app.analysis(app.root_id).result
    kept = app.files()
    app.service._results.save(app.sid, session.dataset, "SELECT 1", (), reference.columns, [])
    app.repository.begin_run(app.sid, StateTransition(
        transition_id="t", request_id="lost", session_id=app.sid, parent_id=app.root_id,
        expected_revision=session.revision, status="running"))
    again = build_service(app.root, fallback_proposer, keyword_caller)
    assert app.files() == kept
    assert again._repository.get_run(app.sid, "lost").status == "failed"


def test_one_log_line_per_run_with_stage_timings_and_no_message_text(app, caplog):
    caplog.set_level(logging.INFO, logger="exploration.jobs")
    job = app.ask(app.root_id, "only the UK")
    lines = [r.getMessage() for r in caplog.records if job.correlation_id in r.getMessage()]
    assert len(lines) == 1 and "only the UK" not in lines[0]
    assert {"interpret", "execute", "commit", "total"} <= set(job.timings)


def test_same_state_gives_the_same_checksum_and_spec(app):
    first, second = (app.analysis(app.ask(app.root_id, "only the UK").result["analysis_id"])
                     for _ in range(2))
    assert first.analysis_id != second.analysis_id
    assert first.result.checksum == second.result.checksum
    assert first.visualization == second.visualization and first.query == second.query
