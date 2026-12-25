"""Mapping parity. No DAX engine runs here: exact DAX text plus SQL-side expected numbers."""
import uuid

import pytest

from exploration.__main__ import build_service
from exploration.export import ExportBlocked, ExportItem, ExportSpec
from exploration.export import build_spec as freeze
from exploration.heuristics import fallback_proposer
from exploration.models import (Analysis, ColumnOperand, ColumnSchema, DatasetState, Dimension,
                                ExecutedQuery, ExportSelection, FieldRef, Filter, Metric, ResultColumn,
                                ResultReference, TableSchema, ToolRun)
from exploration.planner import plan_query
from exploration.visualization import build_spec, to_ref
from pbir.analysis_adapter import adapt, dax
from tests.test_analytical_integration import app, child, compared, rows_of  # noqa: F401

COLUMNS = [("order_id", "string"), ("country", "string"), ("amount", "integer")]
DATA = [("A", "UK", 10), ("A", "UK", 20), ("B", "Germany", 30), (None, "UK", 6),
        ("C", "Germany", None)]


def ref(column):
    return FieldRef(table="sales", column=column)


def metric(kind, column, mid):
    return Metric(id=mid, name=mid, kind=kind, grain="row",
                  expression=ColumnOperand(field=ref(column)))


PER_ORDER = Metric(id="per_order", name="Revenue per order", kind="ratio", grain="order",
                   numerator=metric("sum", "amount", "revenue"),
                   denominator=metric("count_distinct", "order_id", "orders"))
DATASET = DatasetState(dataset_id="d", source_fingerprint="f", tables=(TableSchema(
    name="sales", columns=tuple(ColumnSchema(name=n, type=t) for n, t in COLUMNS)),))


def run_sql(plan, data=DATA):
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sales (order_id TEXT, country TEXT, amount INTEGER)")
    db.executemany("INSERT INTO sales VALUES (?, ?, ?)", data)
    return [list(r) for r in db.execute(plan.query.sql, plan.query.params)]


def analysis(aid="a1", filters=(), dimensions=("country",), metrics=(PER_ORDER,), **extra):
    dims = tuple(Dimension(field=ref(d)) for d in dimensions)
    plan = plan_query(DATASET, metrics, dims, filters=filters)
    rows = run_sql(plan)
    visual = build_spec(title="t", metrics=metrics, dimensions=dims, columns=plan.columns,
                        rows=rows)
    result = ResultReference(result_id=aid, dataset_id="d", dataset_version=1,
                             source_fingerprint="f", query_hash="q", checksum="c",
                             row_count=len(rows), columns=plan.columns)
    return Analysis(analysis_id=aid, session_id="s", dataset_id="d", dataset_version=1,
                    metrics=metrics, filters=filters, dimensions=dims, query=plan.query,
                    result=result, visualization=to_ref(visual), **extra), rows


def mapped(*pairs, data=DATA, title="Same"):
    spec = ExportSpec(session_id="s", dataset_id="d", dataset_version=1, source_fingerprint="f",
                      report_title="R",
                      items=tuple(ExportItem(title=title, analysis=a) for a, _ in pairs))
    rows = {a.analysis_id: r for a, r in pairs}
    names = [c for c, _ in COLUMNS]
    return adapt(spec, {"sales": COLUMNS}, lambda a: rows[a.analysis_id],
                 lambda t, c: [r[names.index(c)] for r in data])


UK = Filter(field=ref("country"), op="eq", value="UK")


def test_revenue_per_order_dax_and_expected_numbers():
    a, rows = analysis()
    assert rows == [["Germany", 30.0 / 2], ["UK", 36.0]]  # null id kept in the numerator
    assert dax(PER_ORDER, ()) == (
        "DIVIDE(SUM('sales'[amount]), IF(COUNTROWS('sales') > 0, "
        "DISTINCTCOUNTNOBLANK('sales'[order_id]) + 0))")
    out = mapped((a, rows))
    assert out.visuals[0].route == "live" and out.tables[0].measures[0].dax == dax(PER_ORDER, ())


def test_every_filter_is_in_the_dax_and_same_titles_do_not_collide():
    low = Filter(field=ref("amount"), op="gt", value=5)
    uk = analysis("a1", filters=(UK, low))
    de = analysis("a2", filters=(Filter(field=ref("country"), op="eq", value="Germany"),))
    out = mapped(uk, de)
    first, second = (m.dax for m in out.tables[0].measures)
    assert "'sales'[country] = \"UK\"" in first and "'sales'[amount] > 5" in first
    assert "NOT ISBLANK('sales'[amount])" in first and '"Germany"' in second
    assert len({v.visual_id for v in out.visuals}) == 2
    assert len({m.name for m in out.tables[0].measures}) == 2
    assert uk[1] == [["UK", 36.0]] and de[1] == [["Germany", 15.0]]


def test_case_variants_and_blank_results_fall_back_to_a_snapshot():
    a, rows = analysis()
    out = mapped((a, rows), data=[*DATA, ("D", "uk", 1)])
    assert out.visuals[0].route == "snapshot"
    assert out.tables[0].rows == [[*r, i] for i, r in enumerate(rows)]
    assert out.tables[0].measures[0].dax.startswith("SELECTEDVALUE(")
    assert mapped((a, [["UK", None]])).visuals[0].route == "snapshot"


def test_date_filters_and_multiline_values_use_a_snapshot():
    for extra in (Filter(field=ref("country"), op="ne", value="1 High St\nLondon"),):
        a, rows = analysis(filters=(extra,))
        assert mapped((a, rows)).visuals[0].route == "snapshot"


def test_keys_that_differ_only_by_case_are_shown_as_a_table():
    a, rows = analysis()
    out = mapped((a, [["uk", 1.0], ["UK", 2.0]]), data=[*DATA, ("D", "uk", 1)])
    assert out.visuals[0].chart == "table"


@pytest.mark.parametrize("tool", ["trend", "anomaly", "comparison"])
def test_tool_outputs_are_labelled_snapshots_with_provenance(tool):
    run = ToolRun(tool=tool, method=f"{tool}_method", version="1", parameters_json='{"k": 1}',
                  result_json="{}")
    a, rows = analysis(tool_runs=(run,))
    out = mapped((a, rows))
    table, visual = out.tables[0], out.visuals[0]
    assert visual.route == "snapshot" and visual.title == "Same (snapshot)"
    assert table.annotations["source_fingerprint"] == "f"
    assert table.annotations["method"] == f"{tool}_method 1"
    assert table.annotations["parameters"] == '{"k": 1}'
    assert [r[:2] for r in table.rows] == rows


def test_unmappable_analysis_blocks_the_export_with_its_id():
    good, bad = analysis("good"), analysis("bad")
    broken = bad[0].model_copy(update={"visualization": bad[0].visualization.model_copy(
        update={"spec_json": "{}"})})
    with pytest.raises(ExportBlocked) as blocked:
        mapped(good, (broken, bad[1]))
    assert [d.analysis_id for d in blocked.value.diagnostics] == ["bad"]


def test_uk_germany_series_keeps_the_series_binding_and_sort():
    a, rows = analysis(dimensions=("order_id", "country"), metrics=(metric("sum", "amount", "m"),),
                       filters=(Filter(field=ref("order_id"), op="not_null"),))
    visual = mapped((a, [r for r in rows if r[2] is not None])).visuals[0]
    assert (visual.chart, visual.category, visual.series) == ("bar", "order_id", "country")


def test_workflow_comparison_and_anomalies_map_to_snapshots(app):
    _, comparison = compared(app)
    anomalies = child(app, comparison.analysis_id, "find anomalies")
    data = app.repository.get_session(app.sid).dataset
    for item in (comparison, anomalies):
        app.repository.pin(app.sid, item.analysis_id)
    frozen = freeze(app.repository, app.service._results, ExportSelection(
        session_id=app.sid, dataset_id=data.dataset_id, dataset_version=data.version,
        analysis_ids=(comparison.analysis_id, anomalies.analysis_id), report_title="R"))
    out = adapt(frozen, {t.name: [(c.name, c.type) for c in t.columns] for t in data.tables},
                lambda a: rows_of(app, a), lambda t, c: [])
    assert {v.route for v in out.visuals} == {"snapshot"}
    main = [t for t in out.tables if t.name.startswith("snapshot_")]
    assert [tuple(r[:-1]) for r in main[0].rows] == list(rows_of(app, comparison))
    assert any(t.name.startswith("details_") for t in out.tables)
    assert len(main[0].measures) == 2  # United Kingdom and Germany series
