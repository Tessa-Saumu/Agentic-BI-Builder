"""Library-independent visualization specification for kpi, line, bar and table.

Bindings name result columns, so the web workspace and the Power BI export read
the same description. A spec is stored in `Analysis.visualization` as JSON and
never holds rows, chart-library objects or code.

Result column convention: a metric column is named by its metric id (a wide
comparison adds `<metric id>__<cohort>`), a grouped column by `dimension_column`.
"""
from __future__ import annotations

from typing import Literal, Sequence

from pydantic import Field

from exploration.errors import VisualizationError
from exploration.models import (NUMERIC, ORDERED, Dimension, Frozen, Id, Metric,
                                ResultColumn, Scalar, Sort, Versioned, VisualizationRef)

ChartType = Literal["kpi", "line", "bar", "table"]
COMPILER_TYPES = {"kpi": "card", "line": "lineChart", "bar": "barChart", "table": "table"}
MAX_SHOWN = {"kpi": 1, "line": 500, "bar": 50, "table": 100}
EMPTY_MESSAGE = "No rows match this analysis."


class Binding(Frozen):
    column: Id
    label: Id
    format: Literal["integer", "number", "date", "text", "boolean"]
    unit: str = ""
    metric_id: str | None = None


class SortSpec(Frozen):
    column: Id
    direction: Literal["asc", "desc"] = "asc"


class Reduction(Frozen):
    """How much of the full result is displayed; calculations always use all rows."""

    shown_rows: int = Field(ge=0)
    total_rows: int = Field(ge=0)
    method: Literal["none", "head"] = "none"


class Annotation(Frozen):
    """A marked point, located by a value of a bound dimension column."""

    kind: Id
    column: Id
    at: Scalar
    label: str = ""
    series: Scalar | None = None


class Statistic(Frozen):
    name: Id
    value: Scalar | None
    metric_id: str | None = None


class VisualizationSpec(Versioned):
    type: ChartType
    title: Id
    dimensions: tuple[Binding, ...] = ()  # line/bar: exactly the x axis
    measures: tuple[Binding, ...] = ()
    series: Binding | None = None
    sort: tuple[SortSpec, ...] = ()
    null_display: Literal["gap", "blank"] = "blank"
    empty_message: str = EMPTY_MESSAGE
    reduction: Reduction
    annotations: tuple[Annotation, ...] = ()
    statistics: tuple[Statistic, ...] = ()

    @property
    def compiler_type(self) -> str:
        return COMPILER_TYPES[self.type]

    @property
    def bindings(self) -> tuple[Binding, ...]:
        series = (self.series,) if self.series else ()
        return (*self.dimensions, *series, *self.measures)


def dimension_column(dimension: Dimension) -> str:
    column = dimension.field.column
    return column if dimension.bucket == "none" else f"{column}_{dimension.bucket}"


def dimension_columns(dimensions) -> list[str]:
    """Result names; equal names from two tables are prefixed with the table."""
    names = [dimension_column(d) for d in dimensions]
    return [f"{d.field.table}_{n}" if names.count(n) > 1 else n
            for d, n in zip(dimensions, names)]


def to_ref(spec: VisualizationSpec) -> VisualizationRef:
    return VisualizationRef(type=spec.type, spec_version=spec.schema_version,
                            spec_json=spec.model_dump_json())


def from_ref(ref: VisualizationRef) -> VisualizationSpec:
    spec = VisualizationSpec.model_validate_json(ref.spec_json)
    if (spec.type, spec.schema_version) != (ref.type, ref.spec_version):
        raise VisualizationError("stored specification does not match its reference")
    return spec


def display_rows(spec: VisualizationSpec, rows: Sequence) -> Sequence:
    return rows[:spec.reduction.shown_rows]


def build_spec(*, title: str, metrics: Sequence[Metric], dimensions: Sequence[Dimension],
               columns: Sequence[ResultColumn], rows: Sequence[Sequence],
               sorts: Sequence[Sort] = (), chart: ChartType | None = None,
               series: str | None = None, max_shown: int | None = None,
               annotations: Sequence[Annotation] = (),
               statistics: Sequence[Statistic] = ()) -> VisualizationSpec:
    """Build and validate the spec; `series` names a column that splits the measures."""
    types = {c.name: c.type for c in columns}
    grouped = dimension_columns(dimensions)
    chart = chart or _default_chart(grouped, types)
    if chart in ("line", "bar") and series is None and len(grouped) == 2:
        series = grouped[1]
    measures, metric_columns = [], {}
    for metric in metrics:
        for name in types:
            prefix, _, cohort = name.partition("__")
            if prefix == metric.id:
                label = f"{metric.name} ({cohort})" if cohort else metric.name
                measures.append(_binding(name, label, types, metric))
                metric_columns.setdefault(metric.id, name)
    used = {m.column for m in measures} | {series}
    keys = [n for n in grouped if n != series]
    if chart == "table":  # keep every other column
        keys += [n for n in types if n not in used and n not in keys]
    by_field = {d.field: name for d, name in zip(dimensions, grouped)}
    total = len(rows)
    shown = min(total, MAX_SHOWN[chart] if max_shown is None else max_shown)
    spec = VisualizationSpec(
        type=chart, title=title, measures=tuple(measures),
        dimensions=tuple(_binding(n, n, types) for n in keys),
        series=_binding(series, series, types) if series else None,
        sort=tuple(SortSpec(column=(metric_columns if isinstance(s.by, str) else by_field)
                            .get(s.by, str(s.by)), direction=s.direction) for s in sorts),
        null_display="gap" if chart == "line" else "blank",
        reduction=Reduction(shown_rows=shown, total_rows=total,
                            method="none" if shown == total else "head"),
        annotations=tuple(annotations), statistics=tuple(statistics))
    validate_spec(spec, columns, rows)
    return spec


def validate_spec(spec: VisualizationSpec, columns: Sequence[ResultColumn],
                  rows: Sequence[Sequence]) -> None:
    """Raise `VisualizationError` unless the spec fits these result columns and rows."""
    names = [c.name for c in columns]
    types = {c.name: c.type for c in columns}
    bound = [b.column for b in spec.bindings]
    _require(len(names) == len(types), "result column names are not unique")
    _require(bool(bound), "specification binds no columns")
    _require(len(bound) == len(set(bound)), "a column is bound more than once")
    referenced = bound + [s.column for s in spec.sort] + [a.column for a in spec.annotations]
    missing = sorted(set(referenced) - set(types))
    _require(not missing, f"unknown result columns: {missing}")
    _require(all(len(row) == len(names) for row in rows), "row width does not match columns")
    reduction = spec.reduction
    _require(reduction.total_rows == len(rows) and reduction.shown_rows <= len(rows)
             and (reduction.method == "none") == (reduction.shown_rows == len(rows)),
             "reduction metadata does not match the result")
    if spec.type == "table":
        return
    _require(bool(spec.measures), f"{spec.type} needs a measure")
    for measure in spec.measures:
        _require(types[measure.column] in NUMERIC,
                 f"measure {measure.column!r} is {types[measure.column]}, not numeric")
    if spec.type == "kpi":
        _require(not spec.dimensions and spec.series is None, "kpi takes no dimension")
        _require(len(rows) <= 1, "kpi needs a single row")
        return
    _require(len(spec.dimensions) == 1, f"{spec.type} needs exactly one x dimension")
    if spec.type == "line":
        _require_ordered(spec, names, types, rows)


def _require_ordered(spec, names, types, rows) -> None:
    """Null x values are not plotted; the rest must ascend within each series."""
    x = spec.dimensions[0].column
    _require(types[x] in ORDERED, f"line x axis {x!r} is {types[x]}, not ordered")
    x_at = names.index(x)
    series_at = names.index(spec.series.column) if spec.series else None
    last: dict = {}
    for row in rows:
        value, key = row[x_at], None if series_at is None else row[series_at]
        if value is None:
            continue
        _require(key not in last or last[key] < value, f"line x values of {x!r} must ascend")
        last[key] = value


def _default_chart(grouped: list[str], types: dict[str, str]) -> ChartType:
    if not grouped:
        return "kpi"
    if len(grouped) > 2:
        return "table"
    return "line" if types.get(grouped[0]) == "datetime" else "bar"


def _binding(name: str, label: str, types: dict[str, str],
             metric: Metric | None = None) -> Binding:
    kind = types.get(name, "string")
    formats = {"float": "number", "datetime": "date", "string": "text"}
    return Binding(column=name, label=label, format=formats.get(kind, kind),
                   unit=metric.unit if metric else "", metric_id=metric.id if metric else None)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise VisualizationError(message)
