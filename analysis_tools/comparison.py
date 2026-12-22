"""Align two cohorts of one metric by key and compute their differences.

`left` is the group or current period, `right` the baseline. The absolute delta
is left - right, in the metric's unit. The relative delta is (left - right) /
right, a fraction (0.5 is +50%), defined only for a positive baseline.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Literal, Sequence

from pydantic import model_validator

from exploration.models import Comparison, Dimension, Filter, Frozen, Metric, Scalar

Key = tuple[Scalar | None, ...]
Shift = Literal["none", "prior_year", "prior_period"]
Status = Literal["ok", "missing_left", "missing_right", "null_value",
                 "zero_baseline", "negative_baseline"]


class MetricMismatch(ValueError):
    """The two sides do not measure the same thing."""


def effective_filters(shared: Sequence[Filter], comparison: Comparison
                      ) -> tuple[tuple[Filter, ...], tuple[Filter, ...]]:
    """Each cohort's scope: its filters replace shared ones on the compared fields."""
    fields = {f.field for f in (*comparison.left.filters, *comparison.right.filters)}
    kept = tuple(f for f in shared if f.field not in fields)
    return kept + comparison.left.filters, kept + comparison.right.filters


class Observation(Frozen):
    key: Key
    value: int | float | None


class Side(Frozen):
    label: str
    metric: Metric
    scope: tuple[Filter, ...]
    rows: tuple[Observation, ...]
    coverage: tuple[date, date] | None = None  # first and last day with complete data


class ComparisonInput(Frozen):
    basis: Literal["segment", "period", "baseline"]
    grain: tuple[Dimension, ...] = ()  # the alignment keys, in row key order
    shift: Shift = "none"  # how far right keys move forward to meet left keys
    left: Side
    right: Side

    @model_validator(mode="after")
    def _keys(self):
        for side in (self.left, self.right):
            keys = [row.key for row in side.rows]
            if any(len(key) != len(self.grain) for key in keys):
                raise ValueError(f"{side.label}: row keys do not match the grain")
            if len(keys) != len(set(keys)):
                raise ValueError(f"{side.label}: duplicate alignment keys")
        if self.shift != "none" and sum(d.bucket != "none" for d in self.grain) != 1:
            raise ValueError("a period shift needs exactly one calendar bucket in the grain")
        return self


class ComparisonRow(Frozen):
    key: Key  # in left (current) terms
    right_key: Key  # the baseline's own key, before any shift
    left: int | float | None
    right: int | float | None
    left_missing: bool
    right_missing: bool
    absolute_delta: int | float | None
    relative_delta: float | None
    status: Status
    left_incomplete: bool = False
    right_incomplete: bool = False


class Series(Frozen):
    label: str
    points: tuple[tuple[Key, int | float | None], ...]  # None is a gap, not zero


class ComparisonResult(Frozen):
    basis: str
    metric: Metric
    grain: tuple[Dimension, ...]
    shift: Shift
    left_scope: tuple[Filter, ...]
    right_scope: tuple[Filter, ...]
    baseline_includes_selection: bool | None  # None unless basis is "baseline"
    rows: tuple[ComparisonRow, ...]
    series: tuple[Series, Series]


def compare(data: ComparisonInput) -> ComparisonResult:
    left, right = data.left, data.right
    if left.metric != right.metric:
        raise MetricMismatch(f"cannot compare {left.metric.id!r} with {right.metric.id!r}: "
                             "the metric definitions differ")
    current = {row.key: row for row in left.rows}
    baseline = {_shift(row.key, data.grain, data.shift): row for row in right.rows}
    keys = sorted(current.keys() | baseline.keys(),
                  key=lambda k: [(v is None, "" if v is None else v) for v in k])
    rows = tuple(_row(data, key, current.get(key), baseline.get(key)) for key in keys)
    includes = (set(right.scope) <= set(left.scope)) if data.basis == "baseline" else None
    return ComparisonResult(
        basis=data.basis, metric=left.metric, grain=data.grain, shift=data.shift,
        left_scope=left.scope, right_scope=right.scope,
        baseline_includes_selection=includes, rows=rows,
        series=(Series(label=left.label, points=tuple((r.key, r.left) for r in rows)),
                Series(label=right.label, points=tuple((r.key, r.right) for r in rows))))


def _row(data: ComparisonInput, key: Key, left: Observation | None,
         right: Observation | None) -> ComparisonRow:
    a, b = left.value if left else None, right.value if right else None
    right_key = right.key if right else _shift(key, data.grain, data.shift, back=True)
    absolute = None if a is None or b is None else a - b
    relative = absolute / b if absolute is not None and b > 0 else None
    if left is None:
        status = "missing_left"
    elif right is None:
        status = "missing_right"
    elif absolute is None:
        status = "null_value"
    else:
        status = "zero_baseline" if b == 0 else "negative_baseline" if b < 0 else "ok"
    return ComparisonRow(
        key=key, right_key=right_key, left=a, right=b, left_missing=left is None,
        right_missing=right is None, absolute_delta=absolute, relative_delta=relative,
        status=status, left_incomplete=_incomplete(key, data.grain, data.left.coverage),
        right_incomplete=_incomplete(right_key, data.grain, data.right.coverage))


def _shift(key: Key, grain: tuple[Dimension, ...], shift: Shift, back: bool = False) -> Key:
    if shift == "none":
        return key
    step = -1 if back else 1
    return tuple(value if d.bucket == "none" or value is None
                 else _move(str(value), d.bucket, shift, step)
                 for value, d in zip(key, grain))


def _move(value: str, bucket: str, shift: Shift, step: int) -> str:
    year = int(value[:4])
    if shift == "prior_year" or bucket == "year":
        return f"{year + step:04d}{value[4:]}"  # 29 February then matches nothing
    if bucket == "day":
        return (date.fromisoformat(value) + timedelta(days=step)).isoformat()
    size = 12 if bucket == "month" else 4
    index = year * size + int(value[6 if bucket == "quarter" else 5:]) - 1 + step
    year, part = divmod(index, size)
    return f"{year:04d}-Q{part + 1}" if bucket == "quarter" else f"{year:04d}-{part + 1:02d}"


def _incomplete(key: Key, grain: tuple[Dimension, ...],
                coverage: tuple[date, date] | None) -> bool:
    """Whether a calendar bucket reaches outside the days the side covers."""
    for value, dimension in zip(key, grain):
        if coverage is None or value is None or dimension.bucket in ("none", "day"):
            continue
        year = int(str(value)[:4])
        first, months = {"year": (1, 12), "quarter": (None, 3),
                         "month": (None, 1)}[dimension.bucket]
        if dimension.bucket == "quarter":
            first = 3 * int(str(value)[6:]) - 2
        elif dimension.bucket == "month":
            first = int(str(value)[5:])
        end = year * 12 + first - 1 + months
        last = date(end // 12, end % 12 + 1, 1) - timedelta(days=1)
        if date(year, first, 1) < coverage[0] or last > coverage[1]:
            return True
    return False
