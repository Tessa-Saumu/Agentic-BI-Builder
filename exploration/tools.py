"""Adapters from an executed scope to the deterministic analysis tools."""
from __future__ import annotations

import json
from typing import Sequence

from analysis_tools import anomaly, comparison, trend
from exploration.models import (NUMERIC, ORDERED, ColumnOperand, ExecutedQuery,
                                ResultColumn, ToolRun)
from exploration.planner import Plan, plan_query
from exploration.visualization import Annotation, Statistic, dimension_column

DIFFERENCES = ("absolute_change", "relative_change", "status")


def unsupported_reason(plan, dataset) -> str | None:
    """Why the requested tools cannot run on this plan, or None."""
    if plan.comparison is not None:
        if len(plan.metrics) != 1:
            return "A comparison needs exactly one metric."
        metric = plan.metrics[0]
        if (metric.kind in ("min", "max") and isinstance(metric.expression, ColumnOperand)
                and dataset.column_type(metric.expression.field) not in NUMERIC):
            return "A comparison needs a numeric metric."
    if plan.mode.kind == "none":
        return None
    if len(plan.dimensions) == 1:
        dimension = plan.dimensions[0]
        kind = dataset.column_type(dimension.field)
        if dimension.bucket != "none" or (kind in ORDERED and kind != "datetime"):
            return None
    return (f"{plan.mode.kind.capitalize()} analysis needs one ordered dimension, "
            "such as a month.")


def run_comparison(plan, dataset, execute, relationships=None):
    """Query both cohorts over complete data and align them into one wide result.

    `execute(planned)` runs one planned query. Returns (plan, rows, run).
    """
    metric = plan.metrics[0]
    cohorts = (plan.comparison.left, plan.comparison.right)
    scopes = comparison.effective_filters(plan.filters, plan.comparison)
    sides, queries, joined = [], [], {}
    for cohort, scope in zip(cohorts, scopes):
        planned = plan_query(dataset, plan.metrics, plan.dimensions, (), scope,
                             relationships=relationships)
        joined.update(dict.fromkeys(planned.relationship_ids))
        result = execute(planned)
        queries.append(result.query)
        sides.append(comparison.Side(
            label=cohort.label, metric=metric, scope=scope,
            rows=tuple(comparison.Observation(key=r[:-1], value=r[-1]) for r in result.rows)))
    outcome = comparison.compare(comparison.ComparisonInput(
        basis=plan.comparison.basis, grain=plan.dimensions, left=sides[0], right=sides[1]))
    names = tuple(f"{metric.id}__{c.label}" for c in cohorts)
    value_type = planned.columns[-1].type
    # A grouped column may already be called e.g. "status".
    grouped = {c.name.casefold() for c in planned.columns[:-1]}
    differences = [f"comparison_{d}" if d in grouped else d for d in DIFFERENCES]
    columns = (*planned.columns[:-1],
               *(ResultColumn(name=n, type=value_type) for n in names),
               ResultColumn(name=differences[0], type=value_type),
               ResultColumn(name=differences[1], type="float"),
               ResultColumn(name=differences[2], type="string"))
    rows = tuple((*r.key, r.left, r.right, r.absolute_delta, r.relative_delta, r.status)
                 for r in outcome.rows)
    one_sided = sum(r.left_missing or r.right_missing for r in outcome.rows)
    warnings = (f"{one_sided} row(s) have data for only one side.",) if one_sided else ()
    left, right = (c.label for c in cohorts)
    text = tuple(
        f"{', '.join(str(k) for k in r.key) or 'Overall'}: {left} {_number(r.left)}, "
        f"{right} {_number(r.right)}, difference {_number(r.absolute_delta)}."
        for r in outcome.rows[:12])
    run = ToolRun(tool="comparison", method="aligned_difference", version="1.0",
                  parameters_json=plan.comparison.model_dump_json(),
                  result_json=outcome.model_dump_json(), warnings=warnings,
                  queries=tuple(queries), interpretation=text)
    return Plan(queries[0], columns, relationship_ids=tuple(joined)), rows, run


def run_mode(plan, columns: Sequence[ResultColumn], rows, query: ExecutedQuery):
    """Trend or anomaly per cohort series. Returns (run, annotations, statistics)."""
    names = [c.name for c in columns]
    x_name = dimension_column(plan.dimensions[0])
    x_at, metric = names.index(x_name), plan.metrics[0]
    series = [(n.partition("__")[2] or metric.name, i) for i, n in enumerate(names)
              if n.partition("__")[0] == metric.id]
    points = [(label, row[x_at], row[at]) for label, at in series
              for row in rows if row[x_at] is not None]
    analyse = _trend if plan.mode.kind == "trend" else _anomaly
    run, annotations, statistics = analyse(plan, metric, x_name, points, query)
    undated = sum(row[x_at] is None for row in rows)
    if undated:
        warning = f"{undated} row(s) with no {x_name} are left out of the {plan.mode.kind}."
        run = run.model_copy(update={"warnings": (*run.warnings, warning)})
    return run, annotations, statistics


def _trend(plan, metric, x_name, points, query):
    request = trend.TrendInput(
        points=tuple(trend.TrendPoint(series=s, x=x, y=y) for s, x, y in points),
        metric_id=metric.id, unit=metric.unit, grain=plan.dimensions[0].bucket,
        flat_tolerance=plan.mode.flat_tolerance)
    result = trend.analyze_trend(request)
    statistics, text = [], []
    for item in result.series:
        if item.slope is None:
            text.append(f"{item.series}: not enough data to assess a trend "
                        f"({item.observations} observation(s)).")
            continue
        statistics.append(Statistic(name=f"{item.series} slope", value=item.slope,
                                    metric_id=metric.id))
        text.append(f"{item.series}: {item.direction}, slope {_number(item.slope)} "
                    f"{result.slope_unit} over {item.observations} observations.")
    warnings = (*result.warnings, *(w for s in result.series for w in s.warnings))
    run = ToolRun(tool="trend", method=result.method, version=result.version,
                  parameters_json=json.dumps({"grain": request.grain,
                                              "flat_tolerance": request.flat_tolerance,
                                              "missing_policy": request.missing_policy}),
                  result_json=result.model_dump_json(), warnings=warnings,
                  queries=(query,), interpretation=tuple(text))
    return run, (), tuple(statistics)


def _anomaly(plan, metric, x_name, points, query):
    config = anomaly.AnomalyConfig(threshold=plan.mode.threshold)
    result = anomaly.detect_anomalies(anomaly.AnomalyInput(
        metric=metric.id, config=config,
        observations=tuple(anomaly.Observation(key=x, row_index=i, value=y, series=s)
                           for i, (s, x, y) in enumerate(points))))
    annotations = tuple(Annotation(
        kind="anomaly", column=x_name, at=f.key, series=f.series,
        label=f"{f.series} {f.key}: {f.direction} ({_number(f.value)})")
        for f in result.flags)
    statistics, text = [], []
    for item in result.series:
        if item.status != "ok":
            text.append(f"{item.series}: anomalies not assessed ({item.status}, "
                        f"{item.sample_count} usable value(s)).")
            continue
        count = sum(f.series == item.series for f in result.flags)
        statistics.append(Statistic(name=f"{item.series} median", value=item.median,
                                    metric_id=metric.id))
        text.append(f"{item.series}: {count} anomalies in {item.sample_count} values, "
                    f"median {_number(item.median)}.")
    warnings = (*result.warnings, result.limitation)
    run = ToolRun(tool="anomaly", method=result.method, version=result.method_version,
                  parameters_json=config.model_dump_json(),
                  result_json=result.model_dump_json(), warnings=warnings,
                  queries=(query,), interpretation=tuple(text))
    return run, annotations, tuple(statistics)


def _number(value) -> str:
    return "no value" if value is None else f"{value:,.4g}"
