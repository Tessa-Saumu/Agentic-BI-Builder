import math

import pytest
from pydantic import ValidationError

from analysis_tools.anomaly import (
    LIMITATION,
    AnomalyConfig,
    AnomalyInput,
    Observation,
    detect_anomalies,
)

BASE = [10.0, 11, 9, 10, 12, 8, 10, 11, 9, 10]


def run(values, series=None, **config):
    observations = tuple(
        Observation(key=f"k{i}", row_index=i, value=v, series=series[i] if series else None)
        for i, v in enumerate(values)
    )
    return detect_anomalies(AnomalyInput(
        metric="revenue", observations=observations, config=AnomalyConfig(**config)))


def test_planted_spike_and_dip_are_flagged_with_stable_scores():
    values = BASE + [40.0, -20.0]
    result = run(values)
    assert result.status == "ok"
    assert [(f.key, f.row_index, f.value, f.direction, f.expected) for f in result.flags] == [
        ("k10", 10, 40.0, "high", 10.0), ("k11", 11, -20.0, "low", 10.0)]
    assert result.flags[0].score == pytest.approx(0.6745 * 30 / 1.0)
    assert result == run(values)
    assert (result.method, result.method_version, result.sample_count) == (
        "median_mad_modified_z", "1.0", 12)
    assert result.config.threshold == 3.5
    assert result.limitation == LIMITATION


def test_spike_beyond_row_twenty_maps_to_its_observation():
    values = BASE * 3
    values[27] = 100.0
    result = run(values)
    assert [(f.row_index, f.key, f.value) for f in result.flags] == [(27, "k27", 100.0)]
    assert len(result.rows) == 30
    assert result.rows[27].flagged


def test_no_outliers():
    result = run(BASE)
    assert result.status == "ok"
    assert result.flags == ()
    assert all(row.score is not None for row in result.rows)


@pytest.mark.parametrize("values, status", [
    ([5.0] * 8, "constant_series"),
    ([5.0] * 8 + [500.0], "zero_mad"),
    ([1.0, 2, 100, 3], "insufficient_data"),
    ([None] * 6, "insufficient_data"),
    ([], "insufficient_data"),
])
def test_unassessable_series_report_why_and_score_nothing(values, status):
    result = run(values)
    assert result.status == status
    assert result.flags == ()
    assert all(row.score is None for row in result.rows)
    assert result.warnings


def test_missing_and_non_finite_values_are_excluded_with_warnings():
    result = run(BASE + [None, math.nan, math.inf, 40.0])
    assert [f.row_index for f in result.flags] == [13]
    assert (result.sample_count, result.series[0].excluded_count) == (11, 3)
    assert [row.value for row in result.rows[10:13]] == [None, None, None]
    assert result.warnings == (
        "Series: excluded 1 null value(s).", "Series: excluded 2 non-finite value(s).")


def test_series_are_scaled_independently_and_interleaved_order_is_kept():
    small = BASE + [40.0]
    large = [v * 1000 for v in BASE] + [10000.0]
    values = [v for pair in zip(small, large) for v in pair]
    result = run(values, series=["a", "b"] * len(small))
    assert [(f.series, f.row_index, f.value) for f in result.flags] == [("a", 20, 40.0)]
    assert [row.row_index for row in result.rows] == list(range(22))
    assert [s.median for s in result.series] == [10.0, 10000.0]


def test_one_unassessable_series_does_not_hide_the_others():
    result = run(BASE + [1.0], series=["a"] * len(BASE) + ["b"])
    assert result.status == "ok"
    assert [s.status for s in result.series] == ["ok", "insufficient_data"]
    assert any("'b'" in warning for warning in result.warnings)


def test_threshold_controls_flags_and_is_exclusive():
    values = BASE + [16.0]  # score 0.6745 * 6 = 4.047
    assert len(run(values).flags) == 1
    assert run(values, threshold=0.6745 * 6).flags == ()
    assert run(values, threshold=10).flags == ()


@pytest.mark.parametrize("config", [
    {"threshold": 0.5}, {"threshold": 10.1}, {"threshold": math.nan},
    {"min_samples": 2}, {"min_samples": 1001}, {"window": 3},
])
def test_invalid_parameters_are_rejected(config):
    with pytest.raises(ValidationError):
        AnomalyConfig(**config)


def test_duplicate_row_index_is_rejected():
    row = Observation(key="k", row_index=0, value=1.0)
    with pytest.raises(ValidationError):
        AnomalyInput(metric="m", observations=(row, row))
