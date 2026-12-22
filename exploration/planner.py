"""Turn structured metrics and dimensions into one SQLite SELECT.

Identifiers are quoted and values are bound parameters; no SQL text comes from
a caller. Metric columns are named by metric id (see `visualization`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from exploration.datasource import quote
from exploration.models import (ColumnOperand, DatasetState, Dimension, ExecutedQuery,
                                FieldRef, Filter, Metric, ResultColumn, Sort)
from exploration.visualization import dimension_column

_FORMATS = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}


@dataclass(frozen=True)
class Plan:
    query: ExecutedQuery
    columns: tuple[ResultColumn, ...]


def plan_query(dataset: DatasetState, metrics: Sequence[Metric],
               dimensions: Sequence[Dimension] = (), sorts: Sequence[Sort] = (),
               filters: Sequence[Filter] = (), limit: int | None = None) -> Plan:
    for item in (*dimensions, *metrics, *filters):
        item.check(dataset)
    tables = {f.table for f in _fields(dimensions, metrics)}
    tables |= {f.field.table for f in filters}
    if len(tables) != 1:
        raise ValueError("a query reads exactly one table")
    selects, columns, params, names = [], [], [], {}
    for dimension in dimensions:
        name = names[dimension.field] = dimension_column(dimension)
        sql, bound = _bucket(dimension)
        kind = "datetime" if dimension.bucket != "none" else dataset.column_type(dimension.field)
        selects.append(f"{sql} AS {quote(name)}")
        params += bound
        columns.append(ResultColumn(name=name, type=kind))
    for metric in metrics:
        names[metric.id] = metric.id
        selects.append(f"{_aggregate(metric)} AS {quote(metric.id)}")
        columns.append(ResultColumn(name=metric.id, type=_result_type(dataset, metric)))
    sql = f"SELECT {', '.join(selects)} FROM {quote(tables.pop())}"
    if filters:
        clauses = [_condition(dataset, f) for f in filters]
        sql += " WHERE " + " AND ".join(clause for clause, _ in clauses)
        params += [value for _, bound in clauses for value in bound]
    if not dimensions:
        sql += " GROUP BY NULL"  # no matching rows gives no result row, not zeros
    else:
        sql += " GROUP BY " + ", ".join(str(i + 1) for i in range(len(dimensions)))
        order = [f"{quote(names[s.by])} {s.direction.upper()} NULLS LAST"
                 for s in sorts]
        order += [f"{quote(names[d.field])} ASC" for d in dimensions
                  if d.field not in [s.by for s in sorts]]  # stable tie-break
        sql += " ORDER BY " + ", ".join(order)
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return Plan(ExecutedQuery(sql=sql, params=tuple(params)), tuple(columns))


def _fields(dimensions, metrics) -> list[FieldRef]:
    fields = [d.field for d in dimensions]
    for metric in metrics:
        parts = (metric.numerator, metric.denominator) if metric.kind == "ratio" else (metric,)
        for part in parts:
            operand = part.expression
            fields += ([operand.field] if isinstance(operand, ColumnOperand)
                       else [operand.left, operand.right])
    return fields


_COMPARE = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _condition(dataset: DatasetState, item: Filter) -> tuple[str, list]:
    """One WHERE clause. Comparisons never match nulls; use is_null for those."""
    column = quote(item.field.column)
    if item.op in ("is_null", "not_null"):
        return f"{column} IS {'NOT ' if item.op == 'not_null' else ''}NULL", []
    values = list(item.value) if isinstance(item.value, tuple) else [item.value]
    mark = "?"
    if dataset.column_type(item.field) == "datetime":
        # A date-only bound covers the whole day; offsets are converted to UTC.
        kind = "date" if all(len(v) == 10 for v in values) else "datetime"
        column, mark = f"{kind}({column})", f"{kind}(?)"
    if item.op == "between":
        return f"{column} BETWEEN {mark} AND {mark}", values
    if item.op in ("in", "not_in"):
        keyword = "NOT IN" if item.op == "not_in" else "IN"
        return f"{column} {keyword} ({', '.join([mark] * len(values))})", values
    return f"{column} {_COMPARE[item.op]} {mark}", values


def _bucket(dimension: Dimension) -> tuple[str, list[str]]:
    column = quote(dimension.field.column)
    if dimension.bucket == "none":
        return column, []
    if dimension.bucket == "quarter":
        return (f"strftime(?, {column}) || '-Q' || "
                f"((CAST(strftime(?, {column}) AS INTEGER) + 2) / 3)", ["%Y", "%m"])
    return f"strftime(?, {column})", [_FORMATS[dimension.bucket]]


def _operand(metric: Metric) -> str:
    operand = metric.expression
    if isinstance(operand, ColumnOperand):
        return quote(operand.field.column)
    return f"{quote(operand.left.column)} * {quote(operand.right.column)}"


def _aggregate(metric: Metric, only_where: str | None = None) -> str:
    if metric.kind == "ratio":
        below = metric.denominator
        # Rows without an id must not count above the line either.
        present = _operand(below) if below.kind in ("count", "count_distinct") else None
        return (f"{_aggregate(metric.numerator, present)} * 1.0 / "
                f"NULLIF({_aggregate(below)}, 0)")
    value = _operand(metric)
    if only_where:
        value = f"CASE WHEN {only_where} IS NOT NULL THEN {value} END"
    if metric.kind == "count_distinct":
        return f"COUNT(DISTINCT {value})"
    return f"{metric.kind.upper()}({value})"


def _result_type(dataset: DatasetState, metric: Metric) -> str:
    if metric.kind in ("count", "count_distinct"):
        return "integer"
    if metric.kind in ("avg", "ratio"):
        return "float"
    operand = metric.expression
    if isinstance(operand, ColumnOperand):
        return dataset.column_type(operand.field)
    both = {dataset.column_type(operand.left), dataset.column_type(operand.right)}
    return "integer" if both == {"integer"} else "float"
