"""Map frozen analyses to compiler inputs: live DAX where provably equal, else a snapshot."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable, Sequence

from exploration.export import Diagnostic, ExportBlocked, ExportSpec
from exploration.models import Analysis, ColumnOperand, Filter, Metric
from exploration.relationships import Relationship, relationship_problems
from exploration.visualization import VisualizationSpec, dimension_columns, from_ref

Rows = Sequence[Sequence]
ReadRows = Callable[[Analysis], Rows]
ReadColumn = Callable[[str, str], Sequence]  # (source table, column) -> every value
ORDER = "row_order"
_COMPARE = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_DAX = {"sum": "SUM", "avg": "AVERAGE", "min": "MIN", "max": "MAX"}


@dataclass(frozen=True)
class MappedMeasure:
    name: str
    dax: str


@dataclass
class MappedTable:
    name: str
    kind: str                                   # "source" | "snapshot"
    columns: list[tuple[str, str]]              # (name, exploration column type)
    rows: list[list] | None = None              # snapshot data only
    measures: list[MappedMeasure] = field(default_factory=list)
    annotations: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MappedVisual:
    visual_id: str
    analysis_id: str
    title: str
    chart: str                                  # kpi | line | bar | table
    table: str
    route: str                                  # "live" | "snapshot"
    category: str | None = None
    series: str | None = None
    measures: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()               # table visuals: plain columns
    sort: tuple[tuple[str, bool, str], ...] = ()  # (field, is_measure, asc|desc)
    # Columns of related tables: (name used above, table, column).
    sources: tuple[tuple[str, str, str], ...] = ()

    def column(self, name: str) -> tuple[str, str]:
        return next(((t, c) for n, t, c in self.sources if n == name), (self.table, name))


@dataclass
class ExportModel:
    tables: list[MappedTable]
    visuals: list[MappedVisual]
    relationships: list[Relationship] = field(default_factory=list)  # live tables only


def stable_id(analysis_id: str) -> str:
    return hashlib.sha256(analysis_id.encode()).hexdigest()[:16]


def adapt(spec: ExportSpec, schema: dict[str, list[tuple[str, str]]],
          read_rows: ReadRows, read_column: ReadColumn) -> ExportModel:
    """`schema` lists each source table's columns. Every analysis maps or all are reported."""
    model, problems = ExportModel([], []), []
    names = {c.casefold() for columns in schema.values() for c, _ in columns}
    for item in spec.items:
        analysis = item.analysis
        try:
            chart = from_ref(analysis.visualization)
            rows = [list(r) for r in read_rows(analysis)]
            if _live(analysis, rows, item.joins, schema, read_column):
                conflict = _relate(model, item.joins)
                if conflict:
                    problems.append(Diagnostic(analysis_id=analysis.analysis_id,
                                               code="relationship_conflict", reason=conflict))
                    continue
                _map_live(model, analysis, item.title, chart, schema, names, item.joins)
            else:
                _map_snapshot(model, spec, analysis, item.title, chart, rows, names)
        except Exception as exc:  # reported per analysis, never dropped
            problems.append(Diagnostic(analysis_id=analysis.analysis_id, code="unsupported",
                                       reason=f"cannot be mapped to Power BI: {exc}"))
    if problems:
        raise ExportBlocked(tuple(problems))
    return model


# --- route ----------------------------------------------------------------

def _parts(metric: Metric) -> tuple[Metric, ...]:
    return (metric.numerator, metric.denominator) if metric.kind == "ratio" else (metric,)


def _metric_fields(analysis: Analysis):
    for metric in analysis.metrics:
        for part in _parts(metric):
            operand = part.expression
            yield from ([operand.field] if isinstance(operand, ColumnOperand)
                        else [operand.left, operand.right])


def _fields(analysis: Analysis):
    yield from _metric_fields(analysis)
    yield from (d.field for d in analysis.dimensions)
    yield from (f.field for f in analysis.filters)


def _relate(model: ExportModel, joins: Sequence[Relationship]) -> str | None:
    """Add relationships, unless two model versions cannot be active together."""
    merged = {r.id: r for r in (*model.relationships, *joins)}
    sources = [r.from_field for r in merged.values()]
    if len(sources) != len(set(sources)) or relationship_problems(list(merged.values())):
        return ("its relationships conflict with those of another selected analysis; "
                "export them separately")
    model.relationships = list(merged.values())
    return None


def _fact(analysis: Analysis) -> str | None:
    """The one table every metric reads, if there is one."""
    tables = {f.table for f in _metric_fields(analysis)}
    return tables.pop() if len(tables) == 1 else None


def _exact(values: Sequence) -> bool:
    """DAX ignores case and trailing spaces in text; SQL does not."""
    distinct = set(v for v in values if v is not None)
    if not any(isinstance(v, str) for v in distinct):
        return True
    return len({v.rstrip().casefold() for v in distinct}) == len(distinct)


def _matched(join: Relationship, schema, read_column: ReadColumn) -> bool:
    """Same key type and every key found, so Power BI adds no blank row."""
    source, target = join.from_field, join.to_field
    kinds = {dict(schema[f.table])[f.column] for f in (source, target)}
    if len(kinds) != 1 or not kinds <= {"integer", "string"}:
        return False
    keys, found = (read_column(f.table, f.column) for f in (source, target))
    return None not in keys and _exact(keys) and _exact(found) and set(keys) <= set(found)


def _live(analysis: Analysis, rows: list[list], joins: Sequence[Relationship], schema,
          read_column: ReadColumn) -> bool:
    if (analysis.mode.kind != "none" or analysis.comparison or analysis.limit is not None
            or analysis.tool_runs or any(d.bucket != "none" for d in analysis.dimensions)):
        return False
    fact = _fact(analysis)
    reached = {fact}
    for join in joins:  # parents come before children
        if join.from_field.table not in reached or not _matched(join, schema, read_column):
            return False
        reached.add(join.to_field.table)
    if fact is None or any(f.table not in reached for f in _fields(analysis)):
        return False
    for item in analysis.filters:
        if item.op in ("is_null", "not_null"):
            continue
        # DAX cannot compare a date with text, and a measure is written on one line.
        if dict(schema[item.field.table])[item.field.column] == "datetime":
            return False
        values = item.value if isinstance(item.value, tuple) else (item.value,)
        if any(isinstance(v, str) and ("\n" in v or "\r" in v) for v in values):
            return False
    if any(value is None for row in rows for value in row):
        return False  # Power BI hides blank groups that the result shows
    types = {c.name: c.type for c in analysis.result.columns}
    if any(types[n] == "datetime" for n in types):
        return False
    if not all(_exact(read_column(f.table, f.column)) for f in set(_fields(analysis))):
        return False
    return not any(isinstance(v, str) and f.op in ("gt", "gte", "lt", "lte", "between")
                   for f in analysis.filters
                   for v in (f.value if isinstance(f.value, tuple) else (f.value,)))


# --- live DAX -------------------------------------------------------------

def _ref(table: str, column: str) -> str:
    return "'{}'[{}]".format(table.replace("'", "''"), column.replace("]", "]]"))


def _literal(value) -> str:
    if isinstance(value, bool):
        return '"True"' if value else '"False"'  # booleans load as text
    if isinstance(value, str):
        return '"' + value.replace('"', '""') + '"'
    return repr(value)


def _condition(item: Filter) -> str:
    ref = _ref(item.field.table, item.field.column)
    if item.op in ("is_null", "not_null"):
        test = f"ISBLANK({ref})" if item.op == "is_null" else f"NOT ISBLANK({ref})"
    else:
        values = item.value if isinstance(item.value, tuple) else (item.value,)
        if item.op == "between":
            body = f"{ref} >= {_literal(values[0])} && {ref} <= {_literal(values[1])}"
        elif item.op in ("in", "not_in"):
            body = f"{ref} IN {{{', '.join(map(_literal, values))}}}"
            body = body if item.op == "in" else f"NOT ({body})"
        else:
            body = f"{ref} {_COMPARE[item.op]} {_literal(values[0])}"
        test = f"NOT ISBLANK({ref}) && {body}"  # SQL comparisons never match nulls
    return f"KEEPFILTERS(FILTER(ALL({ref}), {test}))"


def _aggregate(metric: Metric) -> str:
    operand = metric.expression
    if isinstance(operand, ColumnOperand):
        table, ref = operand.field.table, _ref(operand.field.table, operand.field.column)
        if metric.kind in _DAX:
            return f"{_DAX[metric.kind]}({ref})"
    else:
        table = operand.left.table
        ref = f"{_ref(table, operand.left.column)} * {_ref(table, operand.right.column)}"
        return f"{_DAX[metric.kind]}X('{table}', {ref})"
    function = "DISTINCTCOUNTNOBLANK" if metric.kind == "count_distinct" else "COUNTA"
    # 0 (not blank) when rows exist but every value is null, as in SQL.
    return f"IF(COUNTROWS('{table}') > 0, {function}({ref}) + 0)"


def dax(metric: Metric, filters: Sequence[Filter]) -> str:
    expression = (f"DIVIDE({_aggregate(metric.numerator)}, {_aggregate(metric.denominator)})"
                  if metric.kind == "ratio" else _aggregate(metric))
    if not filters:
        return expression
    return f"CALCULATE({expression}, {', '.join(map(_condition, filters))})"


def _unique(label: str, key: str, names: set[str]) -> str:
    name = label.replace("[", "(").replace("]", ")")
    if name.casefold() in names:
        name = f"{name} ({key[:8]})"
    while name.casefold() in names:
        name += "_"
    names.add(name.casefold())
    return name


def _label(binding) -> str:
    return f"{binding.label} ({binding.unit})" if binding.unit else binding.label


def _sorts(chart: VisualizationSpec, measures: dict[str, str]):
    return tuple((measures.get(s.column, s.column), s.column in measures, s.direction)
                 for s in chart.sort)


def _source(model, name: str, schema) -> MappedTable:
    table = next((t for t in model.tables if t.name == name), None)
    if table is None:
        table = MappedTable(name, "source", list(schema[name]))
        model.tables.append(table)
    return table


def _map_live(model, analysis, title, chart, schema, names, joins) -> None:
    key = stable_id(analysis.analysis_id)
    source = _fact(analysis)
    table = _source(model, source, schema)
    for join in joins:
        _source(model, join.to_field.table, schema)
    measures = {}
    for binding in chart.measures:
        metric = next(m for m in analysis.metrics if m.id == binding.column)
        name = measures[binding.column] = _unique(_label(binding), key, names)
        table.measures.append(MappedMeasure(name, dax(metric, analysis.filters)))
    keys = dimension_columns(analysis.dimensions)
    sources = tuple((k, d.field.table, d.field.column)
                    for k, d in zip(keys, analysis.dimensions))
    series = chart.series.column if chart.series else None
    category = chart.dimensions[0].column if chart.dimensions and chart.type != "table" else None
    model.visuals.append(MappedVisual(
        visual_id=f"v_{key}", analysis_id=analysis.analysis_id, title=title, chart=chart.type,
        table=source, route="live", category=category, series=series,
        measures=tuple(measures.values()),
        columns=tuple(keys) if chart.type == "table" else (),
        sort=_sorts(chart, measures), sources=sources))


# --- snapshot -------------------------------------------------------------

def _column(name: str, used: set[str]) -> str:
    """One line, and unique the way Power BI compares names (ignoring case)."""
    base = " ".join(name.splitlines())
    candidate, number = base, 2
    while candidate.casefold() in used:
        candidate, number = f"{base} ({number})", number + 1
    used.add(candidate.casefold())
    return candidate


def _folded(value):
    return value.rstrip().casefold() if isinstance(value, str) else value

def _map_snapshot(model, spec, analysis, title, chart, rows, names) -> None:
    key = stable_id(analysis.analysis_id)
    name = f"snapshot_{key}"
    # Bucketed and date values are stored as their ISO text.
    used: set[str] = set()
    renamed = {c.name: _column(c.name, used) for c in analysis.result.columns}
    order = _column(ORDER, used)
    columns = [(renamed[c.name], "string" if c.type == "datetime" else c.type)
               for c in analysis.result.columns]
    table = MappedTable(
        name, "snapshot", [*columns, (order, "integer")],
        rows=[[*row, i] for i, row in enumerate(rows)],
        annotations={"route": "snapshot", "analysis_id": analysis.analysis_id,
                     "source_fingerprint": spec.source_fingerprint,
                     "method": "; ".join(f"{r.method} {r.version}" for r in analysis.tool_runs)
                               or "saved query result",
                     "parameters": "; ".join(r.parameters_json for r in analysis.tool_runs)
                                   or analysis.query.model_dump_json()})
    if analysis.relationship_ids:
        table.annotations.update(
            relationship_ids=", ".join(analysis.relationship_ids),
            relationship_model_version=str(analysis.relationship_model_version),
            executed_sql=analysis.query.sql)
    model.tables.append(table)
    at = [c for c, _ in columns]
    kind = chart.type
    keys = [renamed[b.column]
            for b in (*chart.dimensions, *((chart.series,) if chart.series else ()))]
    # Power BI ignores case and trailing spaces when it groups text.
    if len({tuple(_folded(r[at.index(k)]) for k in keys) for r in rows}) != len(rows):
        kind = "table"  # not one row per key: never let a chart aggregate
    if chart.series and len(chart.measures) > 1:
        kind = "table"  # a Power BI chart takes a legend or several measures, not both
    measures, shown = {}, ()
    if kind == "table":
        shown = tuple(at) + (order,)
    else:
        own = {c.casefold() for c in at} | names
        for binding in chart.measures:
            label = _unique(_label(binding), key, own)
            names.add(label.casefold())
            measures[binding.column] = label
            table.measures.append(MappedMeasure(
                label, f"SELECTEDVALUE({_ref(name, renamed[binding.column])})"))
    heading = f"{title} (snapshot)"
    model.visuals.append(MappedVisual(
        visual_id=f"v_{key}", analysis_id=analysis.analysis_id, title=heading, chart=kind,
        table=name, route="snapshot",
        category=renamed[chart.dimensions[0].column] if kind in ("line", "bar") else None,
        series=renamed[chart.series.column] if chart.series and kind != "table" else None,
        measures=tuple(measures.values()), columns=shown,
        sort=tuple((n if is_measure else renamed[n], is_measure, direction)
                   for n, is_measure, direction in _sorts(chart, measures))))
    _map_details(model, analysis, heading, chart, key, table.annotations)


def _map_details(model, analysis, heading, chart, key, annotations) -> None:
    """Anomaly points and statistics stay visible in a native table."""
    rows = [["point", a.kind, None if a.at is None else str(a.at), a.label]
            for a in chart.annotations]
    rows += [["statistic", s.name, None if s.value is None else str(s.value), s.metric_id]
             for s in chart.statistics]
    if not rows:
        return
    name = f"details_{key}"
    columns = [("record", "string"), ("name", "string"), ("value", "string"), ("note", "string"),
               (ORDER, "integer")]
    model.tables.append(MappedTable(name, "snapshot", columns,
                                    rows=[[*r, i] for i, r in enumerate(rows)],
                                    annotations=annotations))
    model.visuals.append(MappedVisual(
        visual_id=f"d_{key}", analysis_id=analysis.analysis_id, title=f"{heading}: details",
        chart="table", table=name, route="snapshot", columns=tuple(c for c, _ in columns)))
