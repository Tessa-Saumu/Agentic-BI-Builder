"""Hand-calculated sales cases, limits, rejection and repair on real SQLite."""
import sqlite3

import pytest

from exploration.datasource import DataSource, build_database
from exploration.errors import QueryError, QueryRejected, QueryTimeout, ResultTooLarge
from exploration.execution import run_query
from exploration.models import (ColumnSchema, ColumnOperand, DatasetState, Dimension, FieldRef,
                                Filter, Metric, ProductOperand, Sort, TableSchema)
from exploration.planner import plan_query
from exploration.results import ResultStore

TYPES = {"order id": "string", "day": "datetime", "region": "string",
         "quantity": "integer", "price": "integer"}
DATASET = DatasetState(dataset_id="d", source_fingerprint="f", tables=(TableSchema(
    name="data", columns=tuple(ColumnSchema(name=n, type=t) for n, t in TYPES.items())),))
# Order A has two lines; one line has no order id; order C has quantity 0.
ROWS = [("A", "2026-01-05", "north", 2, 10), ("A", "2026-01-05T23:00", "north", 1, 20),
        ("B", "2026-02-01", "south", 3, 10), (None, "2026-02-02", "south", 1, 100),
        ("C", "2026-03-01", "east", 0, 5)]


def ref(column):
    return FieldRef(table="data", column=column)


def metric(key, kind, expression):
    return Metric(id=key, name=key, kind=kind, grain="row", expression=expression)


REVENUE = metric("revenue", "sum", ProductOperand(left=ref("quantity"), right=ref("price")))
ORDERS = metric("orders", "count_distinct", ColumnOperand(field=ref("order id")))
PER_ORDER = Metric(id="per_order", name="P", kind="ratio", grain="row",
                   numerator=REVENUE, denominator=ORDERS)


def where(column, op, value=None):
    return Filter(field=ref(column), op=op, value=value)


@pytest.fixture
def path(tmp_path):
    build_database(tmp_path / "d.db", list(TYPES), list(TYPES.values()),
                   [list(column) for column in zip(*ROWS)])
    return tmp_path / "d.db"


def run(path, tmp_path, *metrics, source=None, repair=None, **options):
    plan = plan_query(DATASET, metrics, **options)
    return run_query(source or DataSource(path, 10), ResultStore(tmp_path), "s1", DATASET,
                     plan, repair)


def stored(tmp_path):
    return list(tmp_path.rglob("*.jsonl"))


def test_revenue_per_order_uses_distinct_non_null_orders(path, tmp_path):
    result = run(path, tmp_path, PER_ORDER)

    # Total revenue 170, including the line without an id, over orders A, B, C.
    assert result.rows == ((pytest.approx(170 / 3),),)
    assert result.reference.row_count == 1 and result.query.sql.startswith("SELECT")


def test_zero_denominator_is_null(path, tmp_path):
    per_unit = Metric(id="u", name="U", kind="ratio", grain="row", numerator=REVENUE,
                      denominator=metric("q", "sum", ColumnOperand(field=ref("quantity"))))

    assert run(path, tmp_path, per_unit, filters=(where("region", "eq", "east"),)).rows == (
        (None,),)


@pytest.mark.parametrize("item,total", [
    (where("day", "between", ("2026-01-01", "2026-01-05")), 40),
    (where("day", "gt", "2026-01-05T12:00:00"), 150),
    (where("region", "in", ("north", "east")), 40),
    (where("region", "not_in", ("north",)), 130),
    (where("region", "ne", "south"), 40),
    (where("order id", "is_null"), 100),
    (where("order id", "not_null"), 70),
    (where("quantity", "gte", 2), 50),
])
def test_typed_filters_are_bound(path, tmp_path, item, total):
    result = run(path, tmp_path, REVENUE, filters=(item,))

    assert result.rows == ((total,),)
    assert "south" not in result.query.sql and "2026" not in result.query.sql


def test_dimension_sort_ties_and_limit(path, tmp_path):
    result = run(path, tmp_path, ORDERS, dimensions=(Dimension(field=ref("region")),),
                 sorts=(Sort(by="orders", direction="desc"),), limit=2)

    assert result.rows == (("east", 1), ("north", 1))


@pytest.mark.parametrize("dimensions", [(), (Dimension(field=ref("day"), bucket="month"),)])
def test_empty_segment_is_a_distinct_valid_result(path, tmp_path, dimensions):
    result = run(path, tmp_path, REVENUE, dimensions=dimensions,
                 filters=(where("region", "eq", "west' OR 1=1 --"),))

    assert result.empty and result.reference.row_count == 0


@pytest.mark.parametrize("limits,error", [
    ({"timeout_seconds": 0}, QueryTimeout),
    ({"max_rows": 2}, ResultTooLarge),
    ({"max_bytes": 10}, ResultTooLarge),
])
def test_limit_breaches_fail_and_store_nothing(path, tmp_path, limits, error):
    source = DataSource(path, 10, **limits)

    with pytest.raises(error):
        run(path, tmp_path, REVENUE, source=source,
            dimensions=(Dimension(field=ref("day"), bucket="day"),))
    assert not stored(tmp_path)


@pytest.mark.parametrize("sql", [
    "DELETE FROM data", "UPDATE data SET price = 0", "DROP TABLE data",
    "SELECT 1; DELETE FROM data", "ATTACH DATABASE ':memory:' AS x",
    "PRAGMA table_info(data)", "SELECT load_extension('x')", "SELECT * FROM sqlite_master",
    "SELECT randomblob(10)",
])
def test_unsafe_sql_is_rejected(path, sql):
    with pytest.raises((QueryRejected, sqlite3.Error)) as caught:
        DataSource(path, 10).query(sql)

    assert isinstance(caught.value, QueryRejected) or "no such" in str(caught.value)


class FailsOnce(DataSource):
    calls = 0

    def query(self, sql, params=(), tables=()):
        self.calls += 1
        if self.calls == 1:
            raise sqlite3.OperationalError("boom")
        return super().query(sql, params, tables)


def test_one_syntax_repair_is_accepted(path, tmp_path):
    result = run(path, tmp_path, REVENUE, source=FailsOnce(path, 10),
                 repair=lambda sql, error: sql + " ;")

    assert result.rows == ((170,),) and result.query.sql.endswith(";")


@pytest.mark.parametrize("change", [
    lambda sql: sql.replace(" WHERE \"region\" = ?", " WHERE ? IS NOT NULL"),
    lambda sql: sql.replace("SUM(", "AVG("),
    lambda sql: sql.replace('FROM "data"', "FROM sqlite_master"),
    lambda sql: "DELETE FROM data",
])
def test_repair_cannot_change_intent_or_safety(path, tmp_path, change):
    with pytest.raises(QueryRejected):
        run(path, tmp_path, REVENUE, source=FailsOnce(path, 10),
            filters=(where("region", "eq", "north"),), repair=lambda sql, error: change(sql))
    assert not stored(tmp_path)


def test_repair_is_attempted_only_once(path, tmp_path):
    calls = []

    class AlwaysFails(DataSource):
        def query(self, sql, params=(), tables=()):
            raise sqlite3.OperationalError("boom")

    with pytest.raises(QueryError):
        run(path, tmp_path, REVENUE, source=AlwaysFails(path, 10),
            repair=lambda sql, error: calls.append(sql) or sql)
    assert len(calls) == 1 and not stored(tmp_path)
