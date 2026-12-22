"""Alignment, deltas, periods, baselines, and both cohort queries on real SQLite."""
from datetime import date

import pytest

from analysis_tools.comparison import (ComparisonInput, MetricMismatch, Observation, Side,
                                       compare, effective_filters)
from exploration.datasource import DataSource, build_database
from exploration.execution import execute
from exploration.models import (Cohort, ColumnOperand, ColumnSchema, Comparison, DatasetState,
                                Dimension, FieldRef, Filter, Metric, TableSchema)
from exploration.planner import plan_query

TYPES = {"order id": "string", "day": "datetime", "country": "string", "amount": "integer"}
DATASET = DatasetState(dataset_id="d", source_fingerprint="f", tables=(TableSchema(
    name="data", columns=tuple(ColumnSchema(name=n, type=t) for n, t in TYPES.items())),))


def ref(column):
    return FieldRef(table="data", column=column)


REVENUE = Metric(id="revenue", name="Revenue", kind="sum", grain="row",
                 expression=ColumnOperand(field=ref("amount")))
ORDERS = Metric(id="orders", name="Orders", kind="count_distinct", grain="row",
                expression=ColumnOperand(field=ref("order id")))
PER_ORDER = Metric(id="per_order", name="Per order", kind="ratio", grain="row",
                   numerator=REVENUE, denominator=ORDERS)
MONTH = (Dimension(field=ref("day"), bucket="month"),)


def eq(value):
    return Filter(field=ref("country"), op="eq", value=value)


def side(label, rows, metric=REVENUE, scope=(), coverage=None):
    return Side(label=label, metric=metric, scope=scope, coverage=coverage,
                rows=tuple(Observation(key=key, value=value) for key, value in rows))


def run(left, right, basis="segment", grain=MONTH, shift="none", **options):
    return compare(ComparisonInput(basis=basis, grain=grain, shift=shift,
                                   left=side("L", left, **options),
                                   right=side("R", right, **options)))


def test_aligns_by_key_and_keeps_missing_months_visible():
    result = run([(("2026-03",), 30), (("2026-01",), 15)],
                 [(("2026-02",), 8), (("2026-01",), 10)])
    jan, feb, mar = result.rows
    assert (jan.absolute_delta, jan.relative_delta, jan.status) == (5, 0.5, "ok")
    assert (feb.left, feb.left_missing, feb.status) == (None, True, "missing_left")
    assert (mar.right, mar.absolute_delta, mar.status) == (None, None, "missing_right")
    assert result.series[0].points[1] == (("2026-02",), None)


@pytest.mark.parametrize("left,right,delta,status", [
    (5, 0, 5, "zero_baseline"), (5, -10, 15, "negative_baseline"),
    (None, 10, None, "null_value"), (5, None, None, "null_value")])
def test_undefined_relative_differences(left, right, delta, status):
    row, = run([((), left)], [((), right)], grain=()).rows
    assert (row.absolute_delta, row.relative_delta, row.status) == (delta, None, status)


@pytest.mark.parametrize("bucket,shift,current,prior", [
    ("month", "prior_year", "2026-01", "2025-01"), ("month", "prior_period", "2026-01", "2025-12"),
    ("quarter", "prior_period", "2026-Q1", "2025-Q4"), ("year", "prior_period", "2026", "2025"),
    ("day", "prior_period", "2026-03-01", "2026-02-28")])
def test_calendar_alignment(bucket, shift, current, prior):
    row, = run([((current,), 12)], [((prior,), 10)], basis="period",
               grain=(Dimension(field=ref("day"), bucket=bucket),), shift=shift).rows
    assert (row.key, row.right_key, row.absolute_delta) == ((current,), (prior,), 2)


@pytest.mark.parametrize("bucket,key", [("month", "2026-03"), ("quarter", "2026-Q1"),
                                        ("year", "2026")])
def test_incomplete_periods_are_marked(bucket, key):
    row, = run([((key,), 1)], [((key,), 1)], grain=(Dimension(field=ref("day"), bucket=bucket),),
               coverage=(date(2026, 1, 1), date(2026, 3, 15))).rows
    assert row.left_incomplete and row.right_incomplete
    done, = run([((key,), 1)], [((key,), 1)], grain=(Dimension(field=ref("day"), bucket=bucket),),
                coverage=(date(2026, 1, 1), date(2026, 12, 31))).rows
    assert not done.left_incomplete


def test_different_metric_definitions_are_rejected():
    changed = REVENUE.model_copy(update={"kind": "avg"})
    with pytest.raises(MetricMismatch):
        compare(ComparisonInput(basis="segment", left=side("L", []),
                                right=side("R", [], metric=changed)))


def test_duplicate_keys_are_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        run([(("2026-01",), 1), (("2026-01",), 2)], [])


ROWS = [("A", "2026-01-05", "UK", 100), ("B", "2026-01-06", "Germany", 30),
        ("B", "2026-01-06", "Germany", 30), ("C", "2026-01-07", "Germany", 40),
        ("D", "2026-02-01", "Germany", 50), ("E", "2025-12-01", "Germany", 999)]


@pytest.fixture
def data(tmp_path):
    build_database(tmp_path / "d.db", list(TYPES), list(TYPES.values()),
                   [list(column) for column in zip(*ROWS)])
    return DataSource(tmp_path / "d.db", 10)


def cohorts(data, shared, comparison, basis):
    sides = []
    for cohort, scope in zip((comparison.left, comparison.right),
                             effective_filters(shared, comparison)):
        rows = execute(data, plan_query(DATASET, [PER_ORDER], MONTH, filters=scope))
        sides.append(side(cohort.label, [((month,), value) for month, value in rows],
                          metric=PER_ORDER, scope=scope))
    return compare(ComparisonInput(basis=basis, grain=MONTH, left=sides[0], right=sides[1]))


SINCE = Filter(field=ref("day"), op="gte", value="2026-01-01")


def test_uk_filtered_parent_does_not_restrict_germany(data):
    comparison = Comparison(left=Cohort(label="UK", filters=(eq("UK"),)),
                            right=Cohort(label="Germany", filters=(eq("Germany"),)))
    result = cohorts(data, (SINCE, eq("UK")), comparison, "segment")
    assert result.left_scope == (SINCE, eq("UK"))
    assert result.right_scope == (SINCE, eq("Germany"))
    jan, feb = result.rows
    assert (jan.left, jan.right, jan.absolute_delta, jan.relative_delta) == (100, 50, 50, 1.0)
    assert (feb.right, feb.status) == (50, "missing_left")


def test_group_against_overall_baseline_includes_the_group(data):
    comparison = Comparison(basis="baseline", left=Cohort(label="Germany", filters=(eq("Germany"),)),
                            right=Cohort(label="All"))
    result = cohorts(data, (SINCE, eq("UK")), comparison, "baseline")
    assert result.baseline_includes_selection and result.right_scope == (SINCE,)
    jan = result.rows[0]
    assert (jan.left, jan.right) == (50, pytest.approx(200 / 3))
    assert jan.relative_delta == pytest.approx(-0.25)
