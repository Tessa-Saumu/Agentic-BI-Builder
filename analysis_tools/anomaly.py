"""Median/MAD anomaly detection over a metric series; pure and deterministic.

Score is the modified z-score 0.6745 * (x - median) / MAD, computed per series;
an observation is flagged when abs(score) exceeds the threshold. A series with
too few finite values, all-equal values, or a zero MAD (more than half the
values equal the median) gets no scores and no flags, and says so in its status.
"""

import math
from collections import Counter
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

METHOD = "median_mad_modified_z"
METHOD_VERSION = "1.0"
LIMITATION = (
    "Each value is compared with the median of its whole series. Seasonality and "
    "trends are not modelled, so expected peaks or steady growth may be flagged "
    "and real anomalies may be hidden."
)

Status = Literal["ok", "insufficient_data", "constant_series", "zero_mad"]
Key = str | int | float | None


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Observation(_Frozen):
    key: Key
    row_index: int = Field(ge=0)
    value: float | None
    series: str | None = None


class AnomalyConfig(_Frozen):
    threshold: float = Field(default=3.5, ge=1.0, le=10.0)
    min_samples: int = Field(default=5, ge=3, le=1000)


class AnomalyInput(_Frozen):
    metric: str = Field(min_length=1)
    observations: tuple[Observation, ...]
    config: AnomalyConfig = AnomalyConfig()

    @model_validator(mode="after")
    def _unique_rows(self):
        if len({o.row_index for o in self.observations}) != len(self.observations):
            raise ValueError("row_index values must be unique")
        return self


class AnomalyRow(_Frozen):
    """One input observation: a table row and chart annotation anchor."""

    row_index: int
    key: Key
    series: str | None
    value: float | None
    expected: float | None = None
    score: float | None = None
    flagged: bool = False
    direction: Literal["high", "low"] | None = None


class SeriesSummary(_Frozen):
    series: str | None
    status: Status
    sample_count: int
    excluded_count: int
    median: float | None = None
    mad: float | None = None


class AnomalyResult(_Frozen):
    metric: str
    method: str
    method_version: str
    config: AnomalyConfig
    status: Status
    sample_count: int
    series: tuple[SeriesSummary, ...]
    flags: tuple[AnomalyRow, ...]
    rows: tuple[AnomalyRow, ...]
    warnings: tuple[str, ...]
    limitation: str = LIMITATION


def detect_anomalies(request: AnomalyInput) -> AnomalyResult:
    """Score every series independently; rows keep the input order."""
    groups: dict[str | None, list[Observation]] = {}
    for observation in request.observations:
        groups.setdefault(observation.series, []).append(observation)

    summaries: list[SeriesSummary] = []
    rows: dict[int, AnomalyRow] = {}
    warnings: list[str] = [] if groups else ["No observations were supplied."]
    for name, observations in groups.items():
        summary, scored = _score_series(name, observations, request.config)
        summaries.append(summary)
        rows.update((row.row_index, row) for row in scored)
        warnings.extend(_warnings(summary, observations))

    ordered = tuple(rows[o.row_index] for o in request.observations)
    return AnomalyResult(
        metric=request.metric,
        method=METHOD,
        method_version=METHOD_VERSION,
        config=request.config,
        status=_overall(summaries),
        sample_count=sum(s.sample_count for s in summaries),
        series=tuple(summaries),
        flags=tuple(row for row in ordered if row.flagged),
        rows=ordered,
        warnings=tuple(warnings),
    )


def _finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def _score_series(name, observations, config):
    values = [o.value for o in observations if _finite(o.value)]
    centre = mad = None
    if len(values) < config.min_samples:
        status = "insufficient_data"
    else:
        centre = median(values)
        mad = median(abs(v - centre) for v in values)
        if min(values) == max(values):
            status = "constant_series"
        else:
            status = "zero_mad" if mad == 0 else "ok"

    rows = []
    for o in observations:
        score = None
        if status == "ok" and _finite(o.value):
            score = 0.6745 * (o.value - centre) / mad
        flagged = score is not None and abs(score) > config.threshold
        rows.append(AnomalyRow(
            row_index=o.row_index,
            key=o.key,
            series=name,
            value=o.value if _finite(o.value) else None,
            expected=centre,
            score=score,
            flagged=flagged,
            direction=("high" if score > 0 else "low") if flagged else None,
        ))

    summary = SeriesSummary(
        series=name,
        status=status,
        sample_count=len(values),
        excluded_count=len(observations) - len(values),
        median=centre,
        mad=mad,
    )
    return summary, rows


def _warnings(summary: SeriesSummary, observations) -> list[str]:
    label = "Series" if summary.series is None else f"Series '{summary.series}'"
    excluded = Counter(
        "null" if o.value is None else "non-finite"
        for o in observations if not _finite(o.value)
    )
    found = [f"{label}: excluded {count} {kind} value(s)." for kind, count in excluded.items()]
    reasons = {
        "insufficient_data": f"only {summary.sample_count} usable value(s), too few to assess",
        "constant_series": "all values are equal, so no scores were computed",
        "zero_mad": "median absolute deviation is zero, so no scores were computed",
    }
    if summary.status in reasons:
        found.append(f"{label}: {reasons[summary.status]}.")
    return found


def _overall(summaries: list[SeriesSummary]) -> Status:
    """'ok' if any series was scored, else the shared reason, else insufficient."""
    statuses = {s.status for s in summaries}
    if "ok" in statuses:
        return "ok"
    return statuses.pop() if len(statuses) == 1 else "insufficient_data"
