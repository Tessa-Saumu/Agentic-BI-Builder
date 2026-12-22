"""Turn structured metrics and dimensions into one SQLite SELECT.

Identifiers are quoted and values are bound parameters; no SQL text comes from
a caller. Metric columns are named by metric id (see `visualization`).

Metrics come from one table. Other tables are LEFT JOINed along confirmed
many-to-one relationships, so unmatched or empty keys stay visible as a null
group. Once a query joins, every column is table-qualified.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from exploration.datasource import quote
from exploration.joins import join_path
from exploration.models import (ColumnOperand, DatasetState, Dimension, ExecutedQuery,
                                FieldRef, Filter, Metric, ResultColumn, Sort)
from exploration.relationships import Relationship, RelationshipModel
from exploration.visualization import dimension_columns

_FORMATS = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}


@dataclass(frozen=True)
class Plan:
    query: ExecutedQuery
    columns: tuple[ResultColumn, ...]
    tables: tuple[str, ...] = ()  # every table the query may read
    relationship_ids: tuple[str, ...] = ()


def plan_query(dataset: DatasetState, metrics: Sequence[Metric],
               dimensions: Sequence[Dimension] = (), sorts: Sequence[Sort] = (),
               filters: Sequence[Filter] = (), limit: int | None = None,
               relationships: RelationshipModel | None = None) -> Plan:
    for item in (*dimensions, *metrics, *filters):
        item.check(dataset)
    facts = {f.table for f in _fields((), metrics)}
    if len(facts) != 1:
        raise ValueError("metrics must take all their columns from one table")
    root = facts.pop()
    used = [d.field.table for d in dimensions] + [f.field.table for f in filters]
    joins = join_path(relationships, root, used)
    ref = _qualified if joins else _bare
    selects, columns, params, names = [], [], [], {}
    for dimension, name in zip(dimensions, dimension_columns(dimensions)):
        names[dimension.field] = name
        sql, bound = _bucket(dimension, ref)
        kind = "datetime" if dimension.bucket != "none" else dataset.column_type(dimension.field)
        selects.append(f"{sql} AS {quote(name)}")
        params += bound
        columns.append(ResultColumn(name=name, type=kind))
    for metric in metrics:
        names[metric.id] = metric.id
        selects.append(f"{_aggregate(metric, ref)} AS {quote(metric.id)}")
        columns.append(ResultColumn(name=metric.id, type=_result_type(dataset, metric)))
    sql = f"SELECT {', '.join(selects)} FROM {quote(root)}" + "".join(map(_join, joins))
    if filters:
        clauses = [_condition(dataset, f, ref) for f in filters]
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
    return Plan(ExecutedQuery(sql=sql, params=tuple(params)), tuple(columns),
                (root, *(r.to_field.table for r in joins)), tuple(r.id for r in joins))


def _bare(field: FieldRef) -> str:
    return quote(field.column)


def _qualified(field: FieldRef) -> str:
    return f"{quote(field.table)}.{quote(field.column)}"


def _join(item: Relationship) -> str:
    return (f" LEFT JOIN {quote(item.to_field.table)} ON "
            f"{_qualified(item.from_field)} = {_qualified(item.to_field)}")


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


def _condition(dataset: DatasetState, item: Filter, ref) -> tuple[str, list]:
    """One WHERE clause. Comparisons never match nulls; use is_null for those."""
    column = ref(item.field)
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


def _bucket(dimension: Dimension, ref) -> tuple[str, list[str]]:
    column = ref(dimension.field)
    if dimension.bucket == "none":
        return column, []
    if dimension.bucket == "quarter":
        return (f"strftime(?, {column}) || '-Q' || "
                f"((CAST(strftime(?, {column}) AS INTEGER) + 2) / 3)", ["%Y", "%m"])
    return f"strftime(?, {column})", [_FORMATS[dimension.bucket]]


def _operand(metric: Metric, ref) -> str:
    operand = metric.expression
    if isinstance(operand, ColumnOperand):
        return ref(operand.field)
    return f"{ref(operand.left)} * {ref(operand.right)}"


def _aggregate(metric: Metric, ref) -> str:
    if metric.kind == "ratio":
        return (f"{_aggregate(metric.numerator, ref)} * 1.0 / "
                f"NULLIF({_aggregate(metric.denominator, ref)}, 0)")
    value = _operand(metric, ref)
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
