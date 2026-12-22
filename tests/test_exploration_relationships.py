"""Relationship detection, versioned decisions and multi-table upload."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from exploration.__main__ import build_service
from exploration.errors import QueryRejected
from exploration.heuristics import fallback_proposer
from exploration.ingestion import IngestionService
from exploration.relationships import decide, detect
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app
from tests.test_exploration_web import upload, wait

FIXTURE = Path(__file__).parent / "fixtures" / "relational"
ORDER_CUSTOMER = "orders.customer_id->customers.customer_id"
EXPECTED = {ORDER_CUSTOMER, "orders.product_id->products.product_id",
            "customers.country_code->countries.country_code"}


def files():
    return [("file", (p.name, p.read_bytes(), "text/csv"))
            for p in sorted(FIXTURE.glob("*.csv"))]


def make_client(root):
    return TestClient(create_app(build_service(root, fallback_proposer, keyword_caller)))


def start(client):
    job = wait(client, client.post("/api/sessions", files=files()).json())
    assert job["status"] == "succeeded", job
    return job["session_id"]


def column(kind, *values):
    return (kind, list(values))


def codes(model):
    return {d.code for d in model.diagnostics}


def test_key_needs_matching_type_and_overlap_not_just_a_name():
    model = detect({
        "orders": {"customer_id": column("integer", 1, 2), "region": column("string", "a", "a")},
        "customers": {"customer_id": column("string", "1", "2"),
                      "region": column("string", "x", "y")}})
    assert model.relationships == ()
    assert "disconnected_table" in codes(model)


def test_orphans_and_empty_keys_are_reported_as_evidence():
    model = detect({"orders": {"customer_id": column("string", "a", "b", "z", None, "a")},
                    "customers": {"customer_id": column("string", "a", "b")}})
    evidence = model.relationships[0].evidence
    assert (evidence.orphan_rows, evidence.null_rows, evidence.overlap) == (1, 1, 0.6667)
    assert {"orphan_keys", "nullable_key"} <= codes(model)


@pytest.mark.parametrize("tables, expected", [
    ({"orders": {"customer_id": column("string", "a", "a", "b")},
      "customers": {"customer_id": column("string", "a", "a", "b")}}, "duplicate_key"),
    ({"orders": {"tag_id": column("string", "a", "a")},
      "posts": {"tag_id": column("string", "a", "a")}}, "many_to_many"),
    ({"lines": {"price_id": column("string", "a", "a", "b")},
      "prices": {"price_id": column("string", "a", "a", "b"),
                 "region_code": column("string", "n", "s", "n")}}, "composite_key"),
])
def test_unsupported_shapes_are_rejected_with_a_diagnostic(tables, expected):
    model = detect(tables)
    assert model.relationships == () and expected in codes(model)


def test_ambiguous_paths_are_reported_and_only_one_can_be_confirmed():
    model = detect({
        "orders": {"billing": column("string", "a", "b", "a"), "shipping": column("string", "b", "b", "a")},
        "places": {"place": column("string", "a", "b")}})
    assert "ambiguous_path" in codes(model)
    first, second = (r.id for r in model.relationships)
    confirmed = decide(model, first, "confirmed")
    with pytest.raises(ValueError, match="More than one path"):
        decide(confirmed, second, "confirmed")
    assert "ambiguous_path" not in codes(decide(confirmed, second, "rejected"))


def test_cycles_are_reported():
    ids = column("string", "a", "b")
    assert "cycle" in codes(detect({"left": {"x": ids}, "right": {"y": ids}}))


def test_fixture_candidates_confirm_version_and_restart(tmp_path):
    client = make_client(tmp_path)
    sid = start(client)
    url = f"/api/sessions/{sid}/relationships"
    model = client.get(url).json()["model"]
    assert {r["id"] for r in model["relationships"]} == EXPECTED
    assert {r["status"] for r in model["relationships"]} == {"candidate"}
    assert model["diagnostics"] == []

    repository = SqliteExplorationRepository(tmp_path / "exploration.db")
    before = repository.get_session(sid).analyses
    assert before and {a.relationship_model_version for a in before} == {1}

    body = {"relationship_id": ORDER_CUSTOMER, "status": "confirmed", "expected_version": 1}
    assert client.post(url, json=body).json()["model"]["version"] == 2
    assert client.post(url, json=body).status_code == 409
    assert client.post(url, json={**body, "relationship_id": "no",
                                  "expected_version": 2}).status_code == 404

    restarted = make_client(tmp_path)
    saved = restarted.get(url).json()["model"]
    assert saved["version"] == 2
    assert {r["id"]: r["status"] for r in saved["relationships"]}[ORDER_CUSTOMER] == "confirmed"
    assert repository.get_session(sid).analyses == before
    assert repository.get_relationship_model(sid, 1).relationships[0].status == "candidate"
    node = before[0].analysis_id
    assert restarted.get(f"/api/sessions/{sid}/analyses/{node}").status_code == 200


def test_analysis_data_reads_the_fact_table_only_and_rebuilds(tmp_path):
    repository = SqliteExplorationRepository(tmp_path / "x.db")
    ingest = IngestionService(tmp_path, repository, ResultStore(tmp_path))
    contents = [(p.name, p.read_bytes()) for p in sorted(FIXTURE.glob("*.csv"))]
    loaded = ingest.ingest("s1", *contents[0], contents[1:])
    assert loaded.dataset.tables[0].name == "orders" and loaded.profile.row_count == 6
    total = 'SELECT SUM(quantity * unit_price) FROM "orders"'
    assert loaded.data.query(total)[1] == [(175,)]
    with pytest.raises(QueryRejected):
        loaded.data.query('SELECT * FROM "customers"')
    ingest.cleanup("s1")
    again = IngestionService(tmp_path, repository, ResultStore(tmp_path)).load("s1")
    assert again.data.query(total)[1] == [(175,)]


def test_single_upload_has_no_relationship_model(tmp_path):
    client = make_client(tmp_path)
    sid = upload(client)["session_id"]
    assert client.get(f"/api/sessions/{sid}/relationships").json() == {"model": None}
