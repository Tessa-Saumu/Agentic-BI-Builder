"""Explore, save, select, export and download a PBIP archive."""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from exploration.__main__ import build_service
from exploration.export import build_spec
from exploration.heuristics import fallback_proposer
from exploration.models import ExportSelection
from exploration.publish import ProjectPublisher
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app
from pbir.analysis_adapter import ExportModel, MappedMeasure, MappedTable, MappedVisual
from pbir.compiler import curated
from tests.test_analytical_integration import app, child, compared  # noqa: F401
from tests.test_exploration_web import job_body, start, wait


@pytest.fixture
def client(tmp_path):
    folder = tmp_path / "it's a data dir"
    return TestClient(create_app(build_service(folder, fallback_proposer, keyword_caller)))


def export(client, sid, ids, request_id, title="Report"):
    view = client.get(f"/api/sessions/{sid}").json()
    body = job_body(sid, view, request_id=request_id, analysis_ids=ids, report_title=title)
    return wait(client, client.post(f"/api/sessions/{sid}/exports", json=body).json())


def pin(client, sid, view, count, title=None):
    ids = [a["analysis_id"] for a in view["analyses"][:count]]
    for analysis_id in ids:
        node = f"/api/sessions/{sid}/analyses/{analysis_id}"
        client.post(node + "/pin", json={})
        if title:
            client.post(node + "/rename", json={"title": title})
    return ids


def archive(client, sid):
    response = client.get(f"/api/sessions/{sid}/exports/download")
    assert response.status_code == 200
    return zipfile.ZipFile(io.BytesIO(response.content))


@pytest.mark.parametrize("count", [1, 3])
def test_archive_contains_exactly_the_selection_with_valid_references(client, count):
    sid, view = start(client)
    long_title = "A very long duplicate title with 'quotes' " * 4
    ids = pin(client, sid, view, count, long_title[:190])
    done = export(client, sid, ids, "e1", "My \"Q1\": Bob's report")
    assert done["status"] == "succeeded" and not done["result"]["diagnostics"], done
    zipped = archive(client, sid)
    names = set(zipped.namelist())
    manifest = json.loads(zipped.read("manifest.json"))["visuals"]
    assert list(dict.fromkeys(v["analysis_id"] for v in manifest)) == ids
    assert len({v["visual"] for v in manifest}) == len(manifest)
    pbip = next(n for n in names if n.endswith(".pbip"))
    report = json.loads(zipped.read(pbip))["artifacts"][0]["report"]["path"]
    pointer = json.loads(zipped.read(f"{report}/definition.pbir"))
    model = pointer["datasetReference"]["byPath"]["path"].removeprefix("../")
    for required in ("definition.pbism", "definition/model.tmdl", "definition/expressions.tmdl",
                     "definition/database.tmdl"):
        assert f"{model}/{required}" in names
    assert any("BaseThemes" in n for n in names) and "README.txt" in names
    for visual in manifest:
        path = f"{report}/definition/pages/{visual['page']}/visuals/{visual['visual']}/visual.json"
        assert path in names and len(visual["visual"]) <= 50
        assert f"data/{visual['table']}.csv" in names
        tmdl = zipped.read(f"{model}/definition/tables/{visual['table']}.tmdl").decode()
        assert 'SourceFolder & "\\data\\' in tmdl and "data dir" not in tmdl
    assert "SourceFolder" in zipped.read("README.txt").decode()


def test_failed_export_keeps_the_previous_download_and_publishes_nothing_partial(
        client, tmp_path, monkeypatch):
    sid, view = start(client)
    ids = pin(client, sid, view, 1)
    assert client.get(f"/api/sessions/{sid}/exports/download").status_code == 404
    export(client, sid, ids, "e1")
    before = client.get(f"/api/sessions/{sid}/exports/download").content

    def fail(*args, **kwargs):
        raise OSError("disk full at C:/secret")

    monkeypatch.setattr("exploration.publish.write_curated", fail)
    failed = export(client, sid, ids, "e2")
    assert failed["status"] == "failed" and "secret" not in failed["error"]["message"]
    assert client.get(f"/api/sessions/{sid}/exports/download").content == before
    assert not list(tmp_path.rglob("*.partial"))


def test_downloads_are_isolated_by_session(client):
    first, one = start(client)
    second, _ = start(client)
    export(client, first, pin(client, first, one, 1), "e1")
    assert client.get(f"/api/sessions/{second}/exports/download").status_code == 404
    assert client.get("/api/sessions/unknown/exports/download").status_code == 404


def test_names_are_escaped_and_dangling_bindings_are_refused():
    table = MappedTable("o'brien data", "source", [("unit price", "float")],
                        measures=[MappedMeasure("Bob's total", "SUM('o''brien data'[unit price])")])
    text = curated.table_tmdl(table)
    assert "table 'o''brien data'" in text and "column 'unit price'" in text
    assert "measure 'Bob''s total' =" in text
    visual = MappedVisual("v_1", "a1", "t", "bar", table.name, "live", category="nope",
                          measures=("Bob's total",))
    with pytest.raises(curated.InvalidExport):
        curated.validate(ExportModel([table], [visual]))


def test_live_and_snapshot_routes_are_packaged_with_their_data(app, tmp_path):
    _, comparison = compared(app)
    by_country = next(a for a in app.repository.get_session(app.sid).analyses
                      if [d.field.column for d in a.dimensions] == ["country"])
    filtered = child(app, by_country.analysis_id, "only the UK")
    ids = (filtered.analysis_id, comparison.analysis_id)
    for analysis_id in ids:
        app.repository.pin(app.sid, analysis_id)
    data = app.repository.get_session(app.sid).dataset
    spec = build_spec(app.repository, app.service._results, ExportSelection(
        session_id=app.sid, dataset_id=data.dataset_id, dataset_version=data.version,
        analysis_ids=ids, report_title="R"))
    publisher = ProjectPublisher(tmp_path, app.service._ingestion, app.service._results)
    zipped = zipfile.ZipFile(publisher.publish(spec))
    manifest = json.loads(zipped.read("manifest.json"))["visuals"]
    assert [v["route"] for v in manifest] == ["live", "snapshot"]
    model = "R.SemanticModel/definition/tables"
    live = zipped.read(f"{model}/{manifest[0]['table']}.tmdl").decode()
    assert "CALCULATE(" in live and '"United Kingdom"' in live
    csv_rows = zipped.read(f"data/{manifest[1]['table']}.csv").decode().splitlines()
    assert len(csv_rows) - 1 == comparison.result.row_count
