"""SQL generation: quoting, bound parameters, date buckets, read-only execution."""
import pytest

from exploration.datasource import DataSource, build_database
from exploration.errors import QueryRejected
from exploration.execution import execute
from exploration.models import (ColumnOperand, ColumnSchema, DatasetState, Dimension,
                                FieldRef, Metric, TableSchema)
from exploration.planner import Plan, plan_query
from exploration.models import ExecutedQuery

NAME = 'odd "name"; DROP TABLE data'
DATASET = DatasetState(dataset_id="d", source_fingerprint="f", tables=(TableSchema(
    name="data", columns=(ColumnSchema(name=NAME, type="integer"),
                          ColumnSchema(name="when", type="datetime"))),))


def field(column):
    return FieldRef(table="data", column=column)


@pytest.fixture
def data(tmp_path):
    build_database(tmp_path / "d.db", [NAME, "when"], ["integer", "datetime"],
                   [[1, 2, 4], ["2026-01-31", "2026-04-01 10:00", "2026-04-02T11:00"]])
    return DataSource(tmp_path / "d.db", 10)


@pytest.mark.parametrize("bucket,expected", [
    ("day", [("2026-01-31", 1), ("2026-04-01", 2), ("2026-04-02", 4)]),
    ("month", [("2026-01", 1), ("2026-04", 6)]),
    ("quarter", [("2026-Q1", 1), ("2026-Q2", 6)]),
    ("year", [("2026", 7)]),
])
def test_buckets_with_quoted_identifiers_and_bound_formats(data, bucket, expected):
    metric = Metric(id="m", name="M", kind="sum", grain="row",
                    expression=ColumnOperand(field=field(NAME)))

    plan = plan_query(DATASET, (metric,), (Dimension(field=field("when"), bucket=bucket),))

    assert execute(data, plan) == expected
    assert "%" not in plan.query.sql and plan.query.params


def test_execution_cannot_write(data):
    plan = Plan(ExecutedQuery(sql="DELETE FROM data"), ())

    with pytest.raises(QueryRejected):
        execute(data, plan)
