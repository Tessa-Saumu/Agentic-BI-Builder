"""Application service and web contracts, with real storage and no provider."""
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

import pytest
from fastapi.testclient import TestClient

from exploration.__main__ import build_service
from exploration.heuristics import fallback_proposer
from exploration.models import StateTransition
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app

SALES = (b"order_id,order_date,region,quantity,unit_price\n"
         b"A,2026-01-05,north,2,10\nB,2026-02-01,south,3,10\n")


def wait(client, job):
    url = f"/api/sessions/{job['session_id']}/jobs/{job['request_id']}"
    for _ in range(200):
        status = client.get(url).json()
        if status["status"] in ("succeeded", "failed"):
            return status
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def upload(client, content=SALES, name="sales.csv"):
    response = client.post("/api/sessions", files={"file": (name, content, "text/csv")})
    assert response.status_code == 202
    return wait(client, response.json())


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(build_service(tmp_path, fallback_proposer, keyword_caller)))


def start(client):
    sid = upload(client)["session_id"]
    return sid, client.get(f"/api/sessions/{sid}").json()


def job_body(sid, view, **extra):
    return {"session_id": sid, "parent_analysis_id": view["current_analysis_id"],
            "request_id": "r1", "expected_revision": view["revision"], **extra}


def test_upload_history_paging_and_resume_after_restart(client, tmp_path):
    sid, view = start(client)
    assert view["analyses"] == client.get(f"/api/sessions/{sid}/initial").json()
    aid = view["analyses"][-1]["analysis_id"]
    page = client.get(f"/api/sessions/{sid}/analyses/{aid}?limit=1").json()
    assert len(page["rows"]) == 1 and page["total_rows"] >= 1
    assert page["details"]["query"]["sql"]
    again = TestClient(create_app(build_service(tmp_path, fallback_proposer, keyword_caller)))
    assert again.get(f"/api/sessions/{sid}").json() == view


def test_select_rename_pin_unpin_and_stale_revision(client):
    sid, view = start(client)
    aid = view["analyses"][0]["analysis_id"]
    body = {"analysis_id": aid, "expected_revision": view["revision"]}
    assert client.post(f"/api/sessions/{sid}/select", json=body).json()[
        "current_analysis_id"] == aid
    assert client.post(f"/api/sessions/{sid}/select", json=body).status_code == 409
    node = f"/api/sessions/{sid}/analyses/{aid}"
    client.post(node + "/rename", json={"title": "Mine"})
    pinned = client.post(node + "/pin", json={}).json()["analyses"][0]
    assert (pinned["title"], pinned["saved"]) == ("Mine", True)
    assert not client.post(node + "/unpin", json={}).json()["analyses"][0]["saved"]


def test_invalid_and_cross_session_ids_are_rejected_with_stable_errors(client):
    first, one = start(client)
    second, _ = start(client)
    other = one["analyses"][0]["analysis_id"]
    for url, status in ((f"/api/sessions/{second}/analyses/{other}", 404),
                        ("/api/sessions/nope", 404), ("/api/sessions/BAD!", 404),
                        (f"/api/sessions/{first}/jobs/none", 404),
                        (f"/api/sessions/{first}/analyses/{other}?limit=-1", 400),
                        ("/api/nothing", 404)):
        response = client.get(url)
        assert response.status_code == status, url
        assert set(response.json()["error"]) == {"code", "message", "correlation_id"}


def test_transition_outcome_unsaved_export_and_deduplication(client):
    sid, view = start(client)
    url = f"/api/sessions/{sid}/transitions"
    body = job_body(sid, view, message="by region")
    first = client.post(url, json=body).json()
    done = wait(client, first)
    assert done["status"] == "succeeded" and done["result"]["status"] == "clarification"
    assert client.post(url, json=body).json()["correlation_id"] == first["correlation_id"]
    assert client.post(url, json={**body, "message": "x"}).status_code == 409
    assert client.post(url, json={**body, "request_id": "r2",
                                  "expected_revision": 0}).status_code == 409
    export = job_body(sid, view, request_id="e1", report_title="R",
                      analysis_ids=[view["current_analysis_id"]])
    job = client.post(f"/api/sessions/{sid}/exports", json=export).json()
    assert wait(client, job)["result"]["diagnostics"][0]["code"] == "unsaved"


def test_failures_payload_cap_origin_and_no_paths_leak(client, tmp_path):
    failed = upload(client, name="notes.txt")
    assert failed["status"] == "failed" and str(tmp_path) not in str(failed)
    big = client.post("/api/sessions/x/select", content=b"a" * 70000)
    assert big.json()["error"]["code"] == "payload_too_large"
    foreign = client.post("/api/sessions", headers={"origin": "http://evil.example"})
    assert foreign.status_code == 400
    assert client.get("/api/sessions").status_code in (404, 405)


def test_interrupted_runs_are_failed_at_startup(tmp_path, client):
    sid, view = start(client)
    from exploration.repository import SqliteExplorationRepository
    repo = SqliteExplorationRepository(tmp_path / "exploration.db")
    repo.begin_run(sid, StateTransition(transition_id="t", request_id="q", session_id=sid,
                                        expected_revision=view["revision"]))
    build_service(tmp_path, fallback_proposer)
    assert repo.get_run(sid, "q").status == "failed"


def test_launch_command_serves_persisted_state_on_loopback(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "exploration", "--data-dir", str(tmp_path),
         "--port", str(port), "--test-backend"], cwd=Path(__file__).resolve().parents[1])
    try:
        for _ in range(200):
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/api/sessions/nope")
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        assert response.status_code == 404
        assert (tmp_path / "exploration.db").is_file()
    finally:
        process.terminate()
        process.wait(timeout=10)
