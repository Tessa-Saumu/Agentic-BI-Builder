"""PBIP export of joined analyses: structure, and numbers recomputed from the archive.

Power BI Desktop is not run here; `totals` follows the archived relationships with pandas.
"""
import io
import json
import re
import zipfile

import pandas as pd
import pytest

from exploration.export import ExportBlocked, build_spec
from exploration.models import ExportSelection
from exploration.publish import ProjectPublisher
from tests.test_relational_analysis import COUNTRY, CUSTOMER, PRODUCT, App

MODEL = "R.SemanticModel/definition"


@pytest.fixture
def app(tmp_path):
    return App(tmp_path / "data")


def freeze(app, *analyses):
    for analysis in analyses:
        app.repository.pin(app.sid, analysis.analysis_id)
    data = app.repository.get_session(app.sid).dataset
    return build_spec(app.repository, app.service._results, ExportSelection(
        session_id=app.sid, dataset_id=data.dataset_id, dataset_version=data.version,
        analysis_ids=tuple(a.analysis_id for a in analyses), report_title="R"))


def export(app, tmp_path, *analyses):
    publisher = ProjectPublisher(tmp_path / "out", app.service._ingestion, app.service._results)
    return zipfile.ZipFile(publisher.publish(freeze(app, *analyses)))


def manifest(zipped):
    return json.loads(zipped.read("manifest.json"))


def links(zipped):
    text = zipped.read(f"{MODEL}/relationships.tmdl").decode()
    return re.findall(r"fromColumn: (\w+)\.(\w+)\s+toColumn: (\w+)\.(\w+)", text)


def csv(zipped, table):
    return pd.read_csv(io.BytesIO(zipped.read(f"data/{table}.csv")))


def joined(zipped):
    frame = csv(zipped, "orders")
    for _, key, parent, parent_key in links(zipped):  # parents before children
        frame = frame.merge(csv(zipped, parent), how="left", left_on=key, right_on=parent_key,
                            suffixes=("", f"_{parent}"), validate="many_to_one")
    return frame.assign(revenue=frame.quantity * frame.unit_price)


def totals(zipped, by):
    return joined(zipped).groupby(by).revenue.sum().to_dict()


def visuals(zipped):
    return [json.loads(zipped.read(n))["visual"] for n in zipped.namelist()
            if n.endswith("visual.json")]


def test_country_filter_to_product_comparison_to_zip(app, tmp_path):
    kenya = app.child(app.root, "only Kenya")
    products = app.child(kenya.analysis_id, "compare products")
    zipped = export(app, tmp_path, kenya, products)
    listed = manifest(zipped)
    # The first result is bucketed by month, which has no proven DAX equivalent.
    assert [v["route"] for v in listed["visuals"]] == ["snapshot", "live"]
    assert list(csv(zipped, listed["visuals"][0]["table"]).revenue) == [45, 50, 50]
    assert {t["name"] for t in listed["tables"] if t["kind"] == "source"} == {
        "orders", "customers", "countries", "products"}
    for table in listed["tables"]:
        if table["kind"] != "source":
            continue
        assert table["file"] in zipped.namelist()
        tmdl = zipped.read(f"{MODEL}/tables/{table['name']}.tmdl").decode()
        assert 'SourceFolder & "\\data\\' in tmdl
    assert set(listed["relationships"]) == {CUSTOMER, COUNTRY, PRODUCT}
    assert ("orders", "customer_id", "customers", "customer_id") in links(zipped)
    text = zipped.read(f"{MODEL}/relationships.tmdl").decode()
    assert text.count("crossFilteringBehavior: oneDirection") == 3
    orders = zipped.read(f"{MODEL}/tables/orders.tmdl").decode()
    assert "'countries'[country_name]" in orders and '"Kenya"' in orders
    assert '"Entity": "products"' in json.dumps(visuals(zipped))
    frame = joined(zipped)
    kept = frame[frame.country_name == "Kenya"]
    assert (kept.revenue.sum(), kept.order_id.nunique()) == (145, 3)
    assert kept.groupby("product_name").revenue.sum().to_dict() == {
        "Chair": 40, "Lamp": 75, "Pen": 30}
    assert "SourceFolder" in zipped.read("README.txt").decode()


def test_unfiltered_products_and_countries_match_the_fixture(app, tmp_path):
    products = app.child(app.root, "compare products")
    filtered = app.child(products.analysis_id, "only Kenya")
    zipped = export(app, tmp_path, products, filtered)
    assert [v["route"] for v in manifest(zipped)["visuals"]] == ["live", "live"]
    assert totals(zipped, "product_name") == {"Chair": 40, "Lamp": 75, "Pen": 60}
    assert totals(zipped, "country_name") == {"Kenya": 145, "South Africa": 30}
    orders = joined(zipped).groupby("country_name").order_id.nunique().to_dict()
    assert orders == {"Kenya": 3, "South Africa": 1}


def test_ratio_metric_stays_live_over_the_join(app, tmp_path):
    kenya = app.child(app.root, "only Kenya")
    products = app.child(kenya.analysis_id, "compare products")
    ratio = app.child(products.analysis_id, "revenue per order")
    assert [m.kind for m in ratio.metrics] == ["ratio"]
    zipped = export(app, tmp_path, ratio)
    assert manifest(zipped)["visuals"][0]["route"] == "live"
    orders = zipped.read(f"{MODEL}/tables/orders.tmdl").decode()
    assert "DIVIDE(SUMX(" in orders and "DISTINCTCOUNTNOBLANK" in orders


def test_tool_outputs_are_unrelated_snapshots_with_provenance(app, tmp_path):
    kenya = app.child(app.root, "only Kenya")
    trend = app.child(kenya.analysis_id, "trend")
    compared = app.child(app.root, "compare Kenya")
    zipped = export(app, tmp_path, trend, compared)
    listed = manifest(zipped)
    assert {v["route"] for v in listed["visuals"]} == {"snapshot"}
    assert listed["relationships"] == []
    assert f"{MODEL}/relationships.tmdl" not in zipped.namelist()
    for analysis, visual in zip((trend, compared), (listed["visuals"][0],
                                                    listed["visuals"][-1])):
        tmdl = zipped.read(f"{MODEL}/tables/{visual['table']}.tmdl").decode()
        assert CUSTOMER in tmdl and "Export_executed_sql = SELECT" in tmdl
        assert f"Export_relationship_model_version = {analysis.relationship_model_version}" in tmdl
    assert list(csv(zipped, listed["visuals"][0]["table"]).revenue) == [45, 50, 50]


def test_unmatched_keys_take_the_snapshot_route(tmp_path):
    customers = b"customer_id,customer_name,country_code\nC1,Amina,KE\nC2,Ben,\nC3,Cy,KE\n"
    app = App(tmp_path / "data", customers=customers)
    zipped = export(app, tmp_path, app.child(app.root, "only Kenya"))
    assert manifest(zipped)["visuals"][0]["route"] == "snapshot"
    assert manifest(zipped)["relationships"] == []


def test_spec_freezes_each_version_and_blocks_a_missing_relationship(app):
    kenya = app.child(app.root, "only Kenya")
    app.decide(COUNTRY, "rejected")
    spec = freeze(app, kenya)
    assert {r.id for r in spec.items[0].joins} == {CUSTOMER, COUNTRY}
    stored = app.repository.get_relationship_model
    app.repository.get_relationship_model = lambda sid, version=None: stored(sid, 1)
    with pytest.raises(ExportBlocked) as blocked:
        freeze(app, kenya)
    assert [(d.analysis_id, d.code) for d in blocked.value.diagnostics] == [
        (kenya.analysis_id, "missing_relationship")]


def test_conflicting_relationship_versions_are_refused(app, tmp_path):
    kenya = app.child(app.root, "only Kenya")
    spec = freeze(app, kenya, app.child(kenya.analysis_id, "compare products"))
    first, second = spec.items
    other = second.joins[0].model_copy(update={"id": "other"})  # same column, two links
    second = second.model_copy(update={"joins": (*second.joins, other)})
    publisher = ProjectPublisher(tmp_path / "out", app.service._ingestion, app.service._results)
    with pytest.raises(ExportBlocked) as blocked:
        publisher.publish(spec.model_copy(update={"items": (first, second)}))
    assert [d.code for d in blocked.value.diagnostics] == ["relationship_conflict"]
