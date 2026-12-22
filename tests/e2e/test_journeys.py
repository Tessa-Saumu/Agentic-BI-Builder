"""The five roadmap scenarios, the north-star journey and export cases at service level."""
import io
import json
from pathlib import Path

import pandas as pd
import pytest

from tests.e2e.support import GERMANY, SALES, UK, Journey
from tests.test_relational_analysis import App
from tests.test_relational_export import export, joined, manifest

RAW = Path(__file__).resolve().parents[2] / "data" / "raw"
TOTALS = [u + g for u, g in zip(UK, GERMANY)]


@pytest.fixture
def journey(tmp_path):
    return Journey(tmp_path / "data")


def filters(analysis):
    return [(f.field.column, f.value) for f in analysis.filters]


def test_simple_exploration_save_and_export(journey):
    root = journey.upload()["Revenue by month"]
    assert journey.values(root) == TOTALS
    uk = journey.child(root, "only the UK")
    assert journey.values(uk) == list(UK)
    exported = journey.export(uk)
    assert [v["analysis_id"] for v in exported.visuals] == [uk]
    entry = exported.entry(uk)
    frame = exported.csv(entry["table"])
    assert entry["table"] in exported.binding(uk)
    if entry["route"] == "live":
        frame = frame[frame.country == "United Kingdom"]
        assert (frame.quantity * frame.unit_price).sum() == sum(UK)
    else:
        assert frame.revenue.tolist() == list(UK)


def test_branching_keeps_parents_and_filters_apart(journey):
    root = journey.upload()["Revenue by month"]
    uk = journey.child(root, "only the UK")
    per_order = journey.child(uk, "revenue per order")
    germany = journey.child(root, "Germany")
    parents = [journey.stored(i).parent_id for i in (uk, per_order, germany)]
    assert parents == [root, uk, root]
    assert filters(journey.stored(per_order)) == [("country", "United Kingdom")]
    assert filters(journey.stored(germany)) == [("country", "Germany")]
    assert journey.stored(per_order).metrics[0].kind == "ratio"
    assert journey.values(per_order) == list(UK)  # one UK order per month
    assert journey.values(germany) == list(GERMANY)
    assert journey.values(root) == TOTALS


def test_north_star_with_restart_and_selected_only_export(journey):
    initial = journey.upload()
    root = initial["Revenue by month"]
    uk = journey.child(root, "only the UK")
    per_order = journey.child(uk, "revenue per order")
    compared = journey.child(per_order, "compare with Germany")
    trend = journey.child(compared, "show the trend")
    slowdown = journey.child(compared, "find anomalies")
    chain = [journey.stored(i).parent_id for i in (uk, per_order, compared, trend, slowdown)]
    assert chain == [root, uk, per_order, compared, compared]
    view = journey.view(compared)
    assert view.total_rows == 8
    change = [u - g for u, g in zip(UK, GERMANY)]
    assert journey.values(compared, 3) == change
    for analysis_id, tool in ((trend, "trend"), (slowdown, "anomal")):
        run = journey.stored(analysis_id).tool_runs[-1]
        assert tool in run.tool and run.parameters_json != "{}" and run.result_json
    run = journey.stored(trend).tool_runs[-1]
    slopes = {t["series"]: t["slope"] for t in json.loads(run.result_json)["series"]}
    assert json.loads(run.parameters_json)["grain"] == "month"
    assert slopes["United Kingdom"] == pytest.approx(192 / 42)
    run = journey.stored(slowdown).tool_runs[-1]
    flags = json.loads(run.result_json)["flags"]
    assert json.loads(run.parameters_json)["threshold"] == 3.5
    assert [(f["series"], f["key"], f["value"]) for f in flags] == [("United Kingdom", "2026-06", 100)]
    assert flags[0]["score"] == pytest.approx(0.6745 * (100 - 17) / 4)  # median 17, MAD 4
    for analysis_id in (compared, trend, slowdown):
        stored = journey.stored(analysis_id)
        assert stored.metrics == journey.stored(per_order).metrics
        cohorts = (stored.comparison.left, stored.comparison.right)
        assert [c.filters[0].value for c in cohorts] == ["United Kingdom", "Germany"]
    journey.service.rename(journey.sid, slowdown, "UK revenue slowdown")
    earlier = journey.child(root, "Germany")  # branch from an earlier state

    restarted = Journey(journey.root)
    restarted.sid = journey.sid
    nodes = {n.analysis_id: n for n in restarted.service.session(journey.sid).analyses}
    assert nodes[slowdown].title == "UK revenue slowdown"
    assert nodes[slowdown].parent_id == compared and nodes[earlier].parent_id == root
    assert restarted.values(compared, 3) == change

    exported = restarted.export(slowdown, earlier)
    order = list(dict.fromkeys(v["analysis_id"] for v in exported.visuals))
    assert order == [slowdown, earlier]  # exactly the selection, in its order
    for analysis_id in (slowdown, earlier):
        assert exported.entry(analysis_id)["table"] in exported.binding(analysis_id)
    table = exported.csv(exported.entry(slowdown)["table"])
    assert table.absolute_change.tolist() == change
    germany = exported.entry(earlier)
    if germany["route"] == "snapshot":
        assert exported.csv(germany["table"]).revenue.tolist() == list(GERMANY)


def test_refused_request_leaves_the_session_unchanged(journey):
    root = journey.upload()["Revenue by month"]
    before = journey.service.session(journey.sid)
    result = journey.ask(root, "profit margin by warehouse")
    assert result["status"] != "succeeded" and not result.get("analysis_id")
    after = journey.service.session(journey.sid)
    assert (after.analyses, after.current_analysis_id) == (before.analyses,
                                                           before.current_analysis_id)
    assert journey.values(root) == TOTALS


def test_multi_table_country_filter_product_comparison_export(tmp_path):
    app = App(tmp_path / "data")  # Orders + Customers + Products + Countries, joins confirmed
    kenya = app.child(app.root, "only Kenya")
    products = app.child(kenya.analysis_id, "compare products")
    assert (kenya.parent_id, products.parent_id) == (app.root, kenya.analysis_id)
    exported = export(app, tmp_path, kenya, products)
    assert [v["route"] for v in manifest(exported)["visuals"]] == ["snapshot", "live"]
    kept = joined(exported)
    kept = kept[kept.country_name == "Kenya"]
    assert kept.groupby("product_name").revenue.sum().to_dict() == {
        "Chair": 40, "Lamp": 75, "Pen": 30}


def test_same_title_siblings_and_zero_null_and_missing_periods(journey):
    content = (b"order_id,order_date,country,quantity,unit_price\n"
               b"A,2026-01-05,United Kingdom,1,0\nB,2026-03-05,United Kingdom,1,\nC,2026-04-05,Germany,1,5\n")
    root = journey.upload(content)["Revenue by month"]
    values = journey.values(root)
    assert journey.values(root, 0) == ["2026-01", "2026-03", "2026-04"]  # February not invented
    assert values[0] == 0 and values[1] is None and values[2] == 5
    north = journey.child(root, "only the UK")
    again = journey.child(root, "Germany")
    for analysis_id in (north, again):
        journey.service.rename(journey.sid, analysis_id, "Same title")
    exported = journey.export(north, again)
    pages = {exported.entry(i)["page"] for i in (north, again)}
    tables = {exported.entry(i)["table"] for i in (north, again)}
    assert len(pages) == 2 and len(tables) == 2
    assert exported.csv(exported.entry(north)["table"]).revenue.tolist()[0] == 0
    assert exported.csv(exported.entry(again)["table"]).revenue.tolist() == [5]


@pytest.mark.parametrize("name,title", [("chinook", "Total revenue"),
                                        ("online_retail", "Total revenue"),
                                        ("hr_analytics", "Average MonthlyIncome")])
def test_real_data_totals_match_pandas(journey, name, title):
    content = (RAW / f"{name}.csv").read_bytes()
    if name == "online_retail":  # deterministic sample: the first 20,000 data rows
        content = b"".join(content.splitlines(True)[:20001])
    journey.upload(content, f"{name}.csv")
    frame = pd.read_csv(io.BytesIO(content), encoding_errors="replace")
    expected = {"chinook": lambda: frame.Total.sum(),
                "online_retail": lambda: (frame.Quantity * frame.UnitPrice).sum(),
                "hr_analytics": lambda: frame.MonthlyIncome.mean()}[name]()
    node = next(n for n in journey.service.session(journey.sid).analyses if n.title == title)
    assert journey.values(node.analysis_id, 0) == [pytest.approx(expected)]
