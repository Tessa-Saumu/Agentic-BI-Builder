"""Curation to frozen export specification, over real storage."""
import uuid

import pytest
from fastapi.testclient import TestClient

from exploration.__main__ import build_service
from exploration.export import ExportBlocked, ExportSpecStore, build_spec
from exploration.heuristics import fallback_proposer
from exploration.models import ExportSelection
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app
from tests.test_exploration_web import job_body, start, wait


@pytest.fixture
def world(tmp_path):
    client = TestClient(create_app(build_service(tmp_path, fallback_proposer, keyword_caller)))
    sid, _ = start(client)
    repo = SqliteExplorationRepository(tmp_path / "exploration.db")
    return client, repo, ResultStore(tmp_path), sid


def tree(repo, sid):
    """Two saved descendants of a root that also has an unsaved sibling."""
    root = repo.get_session(sid).analyses[0]
    ids = []
    for title, parent in (("Same", root.analysis_id), ("Same", None), ("Sibling", root.analysis_id)):
        session = repo.get_session(sid)
        child = root.model_copy(update={"analysis_id": uuid.uuid4().hex,
                                        "parent_id": parent or ids[0]})
        repo.add_analysis(sid, child, title, request_id=uuid.uuid4().hex,
                          expected_revision=session.revision)
        ids.append(child.analysis_id)
    for analysis_id in ids[:2]:
        repo.pin(sid, analysis_id)
    return root.analysis_id, ids


def selection(repo, sid, ids, **changes):
    data = repo.get_session(sid).dataset
    return ExportSelection(session_id=sid, dataset_id=data.dataset_id,
                           dataset_version=changes.get("version", data.version),
                           analysis_ids=tuple(ids), report_title="R")


def codes(repo, results, sid, ids, **changes):
    with pytest.raises(ExportBlocked) as blocked:
        build_spec(repo, results, selection(repo, sid, ids, **changes))
    return {(d.analysis_id, d.code) for d in blocked.value.diagnostics}


def test_two_saved_nodes_give_exactly_those_in_order_reproducibly(world):
    _, repo, results, sid = world
    _, (first, second, _) = tree(repo, sid)
    spec = build_spec(repo, results, selection(repo, sid, [second, first]))
    assert [i.analysis.analysis_id for i in spec.items] == [second, first]
    assert [i.title for i in spec.items] == ["Same", "Same"]
    assert spec == build_spec(repo, results, selection(repo, sid, [second, first]))
    single = build_spec(repo, results, selection(repo, sid, [first]))
    assert len(single.items) == 1 and single.content_hash != spec.content_hash


def test_spec_is_immutable_and_unaffected_by_later_changes(world, tmp_path):
    _, repo, results, sid = world
    _, (first, _, _) = tree(repo, sid)
    store = ExportSpecStore(tmp_path)
    spec = build_spec(repo, results, selection(repo, sid, [first]))
    store.save(spec)
    repo.rename(sid, first, "Changed")
    repo.unpin(sid, first)
    with pytest.raises(ValueError):
        spec.report_title = "x"
    assert store.load(sid, spec.content_hash) == spec and spec.items[0].title == "Same"


def test_diagnostics_name_each_blocked_analysis(world, tmp_path):
    _, repo, results, sid = world
    root, (first, second, sibling) = tree(repo, sid)
    assert codes(repo, results, sid, [sibling, "nope"]) == {
        (sibling, "unsaved"), ("nope", "missing_analysis")}
    assert codes(repo, results, sid, [first], version=99) == {(first, "stale_dataset")}
    with pytest.raises(ValueError):
        selection(repo, sid, [])
    stored = repo.get_analysis(sid, first).result
    path = next(tmp_path.rglob(f"{stored.result_id}.jsonl"))
    path.write_bytes(b"[]\n")
    assert (first, "corrupt_result") in codes(repo, results, sid, [first])
    path.unlink()
    assert (first, "missing_result") in codes(repo, results, sid, [first])


def test_unpin_keeps_the_lineage_node(world):
    _, repo, results, sid = world
    _, (first, second, _) = tree(repo, sid)
    repo.unpin(sid, first)
    assert repo.get_analysis(sid, second).parent_id == first
    assert codes(repo, results, sid, [first]) == {(first, "unsaved")}


def test_export_job_freezes_at_submission_and_serves_the_spec(world):
    client, repo, _, sid = world
    _, (first, second, sibling) = tree(repo, sid)

    def export(ids, request_id):
        view = client.get(f"/api/sessions/{sid}").json()
        body = job_body(sid, view, request_id=request_id, report_title="R", analysis_ids=ids)
        response = client.post(f"/api/sessions/{sid}/exports", json=body)
        repo.rename(sid, first, "After submit")
        return wait(client, response.json())["result"]

    done = export([first, second], "e1")
    spec = client.get(f"/api/sessions/{sid}/exports/specs/{done['spec_id']}").json()
    assert [i["title"] for i in spec["items"]] == ["Same", "Same"]
    blocked = export([sibling], "e2")
    assert blocked["spec_id"] is None and blocked["diagnostics"][0]["code"] == "unsaved"
