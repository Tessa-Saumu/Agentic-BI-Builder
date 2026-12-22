"""Visualization specification: four types, binding validation, determinism."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from exploration.errors import VisualizationError
from exploration.models import (ColumnOperand, ColumnSchema, DatasetState, Dimension,
                                FieldRef, Metric, ResultColumn, Sort, TableSchema,
                                VisualizationRef)
from exploration.results import ResultStore
from exploration.visualization import (Annotation, Statistic, build_spec, display_rows,
                                       from_ref, to_ref, validate_spec)

SALES = FieldRef(table="data", column="amount")
MONTH = Dimension(field=FieldRef(table="data", column="when"), bucket="month")
REGION = Dimension(field=FieldRef(table="data", column="region"))
REVENUE = Metric(id="revenue", name="Revenue", kind="sum", grain="row", unit="USD",
                 expression=ColumnOperand(field=SALES))


def cols(*pairs):
    return tuple(ResultColumn(name=n, type=t) for n, t in pairs)


LINE = cols(("when_month", "datetime"), ("revenue", "float"))
ROWS = (("2026-01", 1.0), ("2026-02", None))


def build(columns=LINE, rows=ROWS, dimensions=(MONTH,), **kw):
    return build_spec(title="T", metrics=(REVENUE,), dimensions=dimensions,
                      columns=columns, rows=rows, **kw)


@pytest.mark.parametrize("chart,compiler,columns,rows,dimensions", [
    ("kpi", "card", cols(("revenue", "float")), ((3.0,),), ()),
    ("line", "lineChart", LINE, ROWS, (MONTH,)),
    ("bar", "barChart", cols(("region", "string"), ("revenue", "float")),
     (("n", 2.0),), (REGION,)),
    ("table", "table", cols(("region", "string"), ("note", "string"), ("revenue", "float")),
     (("n", "x", 2.0),), (REGION,)),
])
def test_four_types_round_trip_through_the_persisted_reference(
        chart, compiler, columns, rows, dimensions):
    spec = build(columns, rows, dimensions, chart=chart)

    ref = to_ref(spec)
    loaded = from_ref(VisualizationRef.model_validate_json(ref.model_dump_json()))

    assert (spec.type, spec.compiler_type) == (chart, compiler)
    assert loaded == spec
    assert [b.column for b in spec.bindings] == [c.name for c in columns]
    assert spec.measures[0].metric_id == "revenue" and spec.measures[0].unit == "USD"
    validate_spec(loaded, columns, rows)


def test_default_chart_follows_the_dimensions():
    assert build().type == "line"
    assert build(cols(("revenue", "float")), ((1.0,),), ()).type == "kpi"
    assert build(cols(("region", "string"), ("revenue", "float")), (), (REGION,)).type == "bar"


def test_repeated_loads_of_a_stored_result_give_the_same_specification(tmp_path):
    dataset = DatasetState(dataset_id="d", source_fingerprint="f", tables=(
        TableSchema(name="data", columns=(ColumnSchema(name="amount", type="float"),)),))
    store = ResultStore(tmp_path)
    ref = store.save("s1", dataset, "SELECT 1", (), LINE, ROWS)

    specs = [build(ref.columns, ResultStore(tmp_path).rows("s1", ref, dataset))
             for _ in range(2)]

    assert specs[0] == specs[1] == build()
    assert to_ref(specs[0]).spec_json == to_ref(specs[1]).spec_json


@pytest.mark.parametrize("columns,rows,dimensions,chart,message", [
    (cols(("when_month", "datetime")), (("2026-01",),), (MONTH,), "line", "needs a measure"),
    (cols(("revenue", "float")), ((1.0,),), (MONTH,), "bar", "unknown result columns"),
    (cols(("when_month", "datetime"), ("revenue", "string")), (("2026-01", "a"),),
     (MONTH,), "line", "not numeric"),
    (cols(("region", "string"), ("revenue", "float")), (("n", 1.0),), (REGION,), "line",
     "not ordered"),
    (LINE, (("2026-02", 1.0), ("2026-01", 1.0)), (MONTH,), "line", "must ascend"),
    (LINE, ROWS, (MONTH,), "kpi", "takes no dimension"),
    (cols(("revenue", "float")), ((1.0,), (2.0,)), (), "kpi", "single row"),
    (cols(("revenue", "float")), ((1.0,),), (), "bar", "exactly one x"),
    (LINE, (("2026-01",),), (MONTH,), "line", "row width"),
])
def test_invalid_bindings_fail(columns, rows, dimensions, chart, message):
    with pytest.raises(VisualizationError, match=message):
        build(columns, rows, dimensions, chart=chart)


def test_a_spec_is_rejected_against_other_columns_or_rows():
    spec = build()

    with pytest.raises(VisualizationError, match="unknown result columns"):
        validate_spec(spec, cols(("when_month", "datetime"), ("other", "float")), ROWS)
    with pytest.raises(VisualizationError, match="reduction"):
        validate_spec(spec, LINE, ROWS[:1])
    with pytest.raises(VisualizationError, match="does not match its reference"):
        from_ref(VisualizationRef(type="bar", spec_json=to_ref(spec).spec_json))


def test_nulls_and_empty_results_are_explicit():
    nulls = build(rows=((None, None), ("2026-01", None)))
    empty = build(rows=())

    assert nulls.null_display == "gap"
    assert empty.reduction.total_rows == 0 and empty.empty_message


def test_multiple_series_are_preserved():
    long = cols(("when_month", "datetime"), ("region", "string"), ("revenue", "float"))
    rows = (("2026-01", "n", 1.0), ("2026-01", "s", 2.0), ("2026-02", "n", 3.0))
    split = build(long, rows, (MONTH, REGION), chart="line")
    wide = build(cols(("when_month", "datetime"), ("revenue__2025", "float"),
                      ("revenue__2026", "float")), (("2026-01", 1.0, 2.0),))

    assert split.series.column == "region"
    assert [(m.label, m.metric_id) for m in wide.measures] == [
        ("Revenue (2025)", "revenue"), ("Revenue (2026)", "revenue")]


def test_reduction_states_shown_and_total_rows():
    columns = cols(("region", "string"), ("revenue", "float"))
    rows = tuple((str(i), float(i)) for i in range(60))

    spec = build(columns, rows, (REGION,), sorts=(Sort(by="revenue", direction="desc"),))

    assert (spec.reduction.shown_rows, spec.reduction.total_rows,
            spec.reduction.method) == (50, 60, "head")
    assert len(display_rows(spec, rows)) == 50
    assert spec.sort[0].column == "revenue"


def test_annotations_and_statistics_are_plain_data():
    spec = build(annotations=(Annotation(kind="anomaly", column="when_month", at="2026-01"),),
                 statistics=(Statistic(name="mean", value=1.0, metric_id="revenue"),))

    assert from_ref(to_ref(spec)) == spec
    assert json.loads(to_ref(spec).spec_json)["annotations"][0]["kind"] == "anomaly"


def test_no_charting_library_is_imported():
    code = ("import sys, exploration.visualization; "
            "assert not {'plotly','matplotlib','altair','bokeh'} & set(sys.modules)")
    subprocess.run([sys.executable, "-c", code], check=True,
                   cwd=Path(__file__).resolve().parents[1])
