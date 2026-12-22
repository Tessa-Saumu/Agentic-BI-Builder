"""Deterministic trend description: per-period change and least-squares slope.

Elapsed time is counted in grain periods (days, months, quarters or years);
with grain 'none' it is the numeric x itself, or days for ISO dates.
A series is flat when abs(slope) <= flat_tolerance (metric units per period).
Percentage change is relative to a positive prior value only.
Directions are descriptive: no causal or significance claim is made.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

METHOD = "least_squares_slope_with_period_change"
VERSION = "1.0"
_PATTERNS = {"month": r"(\d{4})-(\d{2})", "quarter": r"(\d{4})-Q([1-4])", "year": r"(\d{4})"}
_PER_YEAR = {"month": 12, "quarter": 4}

Grain = Literal["none", "day", "month", "quarter", "year"]
Status = Literal["ok", "insufficient_data", "duplicate_buckets"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class TrendPoint(_Frozen):
    x: int | float | str
    y: float | None
    series: str = "all"


class TrendInput(_Frozen):
    """Every point of the complete result, never a preview."""

    points: tuple[TrendPoint, ...]
    metric_id: str
    unit: str
    grain: Grain
    scope: dict[str, Any] = Field(default_factory=dict)
    flat_tolerance: float = Field(default=1e-9, ge=0)
    missing_policy: Literal["report", "zero"] = "report"


class TrendRow(_Frozen):
    """One ordered point and its change from the previous period."""

    series: str
    x: int | float | str
    y: float | None
    filled: bool = False
    absolute_change: float | None = None
    percentage_change: float | None = None
    change_status: Literal["ok", "first_point", "missing_value", "gap"] = "first_point"
    percentage_status: Literal[
        "ok", "first_point", "missing_value", "gap", "zero_prior", "negative_prior"
    ] = "first_point"


class SeriesTrend(_Frozen):
    series: str
    status: Status
    direction: Literal["increasing", "decreasing", "flat"] | None = None
    slope: float | None = None
    observations: int
    warnings: tuple[str, ...] = ()


class TrendResult(_Frozen):
    status: Status | Literal["partial"]
    method: str = METHOD
    version: str = VERSION
    metric_id: str
    unit: str
    grain: Grain
    slope_unit: str
    scope: dict[str, Any]
    flat_tolerance: float
    missing_policy: str
    series: tuple[SeriesTrend, ...]
    rows: tuple[TrendRow, ...]
    chart_bindings: dict[str, str] = Field(default_factory=lambda: {"x": "x", "y": "y", "series": "series"})
    warnings: tuple[str, ...] = ()


def _position(x: int | float | str, grain: str) -> float:
    """Place a bucket on the elapsed-time axis; reject a malformed one."""
    if grain == "none" and not isinstance(x, str):
        return x
    if grain in ("none", "day"):
        return date.fromisoformat(str(x)).toordinal()
    match = re.fullmatch(_PATTERNS[grain], str(x))
    if not match or (grain == "month" and not 1 <= int(match[2]) <= 12):
        raise ValueError(f"invalid {grain} bucket: {x!r}")
    if grain == "year":
        return int(match[1])
    return int(match[1]) * _PER_YEAR[grain] + int(match[2]) - 1


def _label(position: int, grain: str) -> str:
    if grain == "day":
        return date.fromordinal(position).isoformat()
    if grain == "year":
        return f"{position:04d}"
    year, index = divmod(position, _PER_YEAR[grain])
    return f"{year:04d}-{index + 1:02d}" if grain == "month" else f"{year:04d}-Q{index + 1}"


def _row(series: str, point: tuple, previous: tuple | None, grain: str) -> TrendRow:
    position, x, y, filled = point
    base = {"series": series, "x": x, "y": y, "filled": filled}
    if previous is None:
        return TrendRow(**base)
    prior_position, _, prior, _ = previous
    # With grain 'none' there is no calendar, so there are no gaps.
    status = "gap" if grain != "none" and position - prior_position > 1 else "ok"
    if status == "ok" and (y is None or prior is None):
        status = "missing_value"
    if status != "ok":
        return TrendRow(**base, change_status=status, percentage_status=status)
    percentage_status = "ok" if prior > 0 else "zero_prior" if prior == 0 else "negative_prior"
    return TrendRow(
        **base,
        absolute_change=y - prior,
        percentage_change=(y - prior) / prior * 100 if prior > 0 else None,
        change_status="ok",
        percentage_status=percentage_status,
    )


def _series(name: str, points: list[TrendPoint], request: TrendInput) -> tuple[SeriesTrend, list[TrendRow]]:
    grain, zero = request.grain, request.missing_policy == "zero"
    if len({isinstance(p.x, str) for p in points}) > 1:
        raise ValueError(f"series {name!r} mixes numeric and text x values")
    ordered = sorted(((_position(p.x, grain), p.x, p.y, False) for p in points), key=lambda p: p[0])
    positions = [p[0] for p in ordered]
    if len(set(positions)) < len(positions):
        rows = [TrendRow(series=name, x=x, y=y) for _, x, y, _ in ordered]
        trend = SeriesTrend(series=name, status="duplicate_buckets", observations=len(ordered),
                            warnings=("duplicate buckets: aggregate before analysis",))
        return trend, rows
    warnings = []
    nulls = sum(p[2] is None for p in ordered)
    gaps = 0 if grain == "none" or not ordered else int(positions[-1] - positions[0]) + 1 - len(ordered)
    if nulls or gaps:
        action = "filled with zero as requested" if zero else "not filled"
        warnings.append(f"{nulls} null value(s) and {gaps} missing period(s) {action}")
    if zero:
        ordered = [(t, x, 0.0, True) if y is None else (t, x, y, f) for t, x, y, f in ordered]
        if gaps:
            present = {p[0]: p for p in ordered}
            ordered = [present.get(t) or (t, _label(t, grain), 0.0, True)
                       for t in range(int(positions[0]), int(positions[-1]) + 1)]
    rows = [_row(name, p, ordered[i - 1] if i else None, grain) for i, p in enumerate(ordered)]
    known = [(t, y) for t, _, y, _ in ordered if y is not None]
    if len(known) < 2:
        trend = SeriesTrend(series=name, status="insufficient_data", observations=len(known),
                            warnings=(*warnings, "at least two observations are required"))
        return trend, rows
    mean_t = sum(t for t, _ in known) / len(known)
    mean_y = sum(y for _, y in known) / len(known)
    slope = sum((t - mean_t) * (y - mean_y) for t, y in known) / sum((t - mean_t) ** 2 for t, _ in known)
    direction = ("flat" if abs(slope) <= request.flat_tolerance
                 else "increasing" if slope > 0 else "decreasing")
    trend = SeriesTrend(series=name, status="ok", direction=direction, slope=slope,
                        observations=len(known), warnings=tuple(warnings))
    return trend, rows


def analyze_trend(request: TrendInput) -> TrendResult:
    """Describe each series independently, in series-name order."""
    grouped: dict[str, list[TrendPoint]] = {}
    for point in request.points:
        grouped.setdefault(point.series, []).append(point)
    results = [_series(name, grouped[name], request) for name in sorted(grouped)]
    trends = tuple(trend for trend, _ in results)
    statuses = {trend.status for trend in trends}
    status = statuses.pop() if len(statuses) == 1 else "partial" if statuses else "insufficient_data"
    if request.grain != "none":
        period = request.grain
    else:
        period = "day" if any(isinstance(p.x, str) for p in request.points) else "x unit"
    return TrendResult(
        status=status,
        metric_id=request.metric_id,
        unit=request.unit,
        grain=request.grain,
        slope_unit=f"{request.unit} per {period}",
        scope=request.scope,
        flat_tolerance=request.flat_tolerance,
        missing_policy=request.missing_policy,
        series=trends,
        rows=tuple(row for _, rows in results for row in rows),
        warnings=() if trends else ("no points supplied",),
    )
