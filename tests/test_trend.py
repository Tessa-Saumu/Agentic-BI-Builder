"""Hand-calculated checks for analysis_tools.trend (tolerance: pytest.approx)."""

import pytest
from pydantic import ValidationError

from analysis_tools.trend import VERSION, TrendInput, TrendPoint, analyze_trend


def run(pairs, grain="month", **options):
    points = tuple(TrendPoint(x=x, y=y) for x, y in pairs)
    return analyze_trend(TrendInput(points=points, metric_id="revenue", unit="USD", grain=grain, **options))


def months(*values):
    return [(f"2026-{i:02d}", v) for i, v in enumerate(values, 1)]


@pytest.mark.parametrize(
    "values, slope, direction",
    [((10, 20, 30), 10, "increasing"), ((30, 20, 10), -10, "decreasing"), ((5, 5, 5), 0, "flat")],
)
def test_known_slopes(values, slope, direction):
    result = run(months(*values))
    assert result.series[0].slope == pytest.approx(slope)
    assert result.series[0].direction == direction
    assert (result.status, result.slope_unit, result.version) == ("ok", "USD per month", VERSION)


def test_period_changes_and_undefined_percentages():
    rows = run(months(10, 15, 0, 5, -5, 1)).rows
    assert [r.absolute_change for r in rows] == [None, 5, -15, 5, -10, 6]
    assert rows[1].percentage_change == pytest.approx(50)
    assert [r.percentage_status for r in rows] == ["first_point", "ok", "ok", "zero_prior", "ok", "negative_prior"]
    assert rows[3].percentage_change is None and rows[5].percentage_change is None


def test_irregular_dates_use_elapsed_days():
    result = run([("2026-01-01", 0), ("2026-01-02", 2), ("2026-01-11", 20)], grain="day")
    assert result.series[0].slope == pytest.approx(2)
    assert result.rows[2].change_status == "gap" and result.rows[2].absolute_change is None


@pytest.mark.parametrize("grain, xs", [("quarter", ("2026-Q4", "2027-Q1")), ("year", ("2026", "2027")), ("none", (1, 2))])
def test_other_grains(grain, xs):
    result = run([(xs[1], 3), (xs[0], 1)], grain=grain)
    assert [r.x for r in result.rows] == list(xs)
    assert result.series[0].slope == pytest.approx(2)


def test_nulls_and_gaps_are_reported_not_filled():
    result = run([("2026-01", 10), ("2026-02", None), ("2026-04", 40)])
    assert [r.y for r in result.rows] == [10, None, 40]
    assert result.series[0].slope == pytest.approx(10)
    assert [r.change_status for r in result.rows] == ["first_point", "missing_value", "gap"]
    assert "1 null value(s) and 1 missing period(s) not filled" in result.series[0].warnings


def test_zero_fill_only_when_requested():
    result = run([("2026-01", 10), ("2026-02", None), ("2026-04", 40)], missing_policy="zero")
    assert [(r.x, r.y, r.filled) for r in result.rows] == [
        ("2026-01", 10, False), ("2026-02", 0, True), ("2026-03", 0, True), ("2026-04", 40, False)
    ]


def test_segments_are_independent_and_output_is_repeatable():
    points = tuple(
        TrendPoint(x=f"2026-0{i}", y=y, series=name)
        for name, values in (("b", (3, 2)), ("a", (1, 2)), ("c", (9,)))
        for i, y in enumerate(values, 1)
    )
    request = TrendInput(points=points, metric_id="m", unit="u", grain="month", scope={"country": "KE"})
    result = analyze_trend(request)
    assert [(s.series, s.direction, s.status) for s in result.series] == [
        ("a", "increasing", "ok"), ("b", "decreasing", "ok"), ("c", None, "insufficient_data")
    ]
    assert result.status == "partial" and result.scope == {"country": "KE"}
    reordered = request.model_copy(update={"points": points[::-1]})
    assert analyze_trend(reordered) == result


@pytest.mark.parametrize("pairs", [[], [("2026-01", 1)], [("2026-01", None), ("2026-02", None)]])
def test_insufficient_data(pairs):
    result = run(pairs)
    assert result.status == "insufficient_data"
    assert all(s.slope is None and s.direction is None for s in result.series)


def test_duplicate_buckets_get_a_status():
    result = run([("2026-01", 1), ("2026-01", 2)])
    assert result.status == "duplicate_buckets" and result.series[0].slope is None


def test_change_after_observation_20_changes_the_result():
    pairs = [(i, 1.0) for i in range(30)]
    changed = pairs[:25] + [(25, 100.0)] + pairs[26:]
    assert run(pairs, grain="none").series[0].direction == "flat"
    assert run(changed, grain="none").series[0].direction == "increasing"


@pytest.mark.parametrize("pairs, grain", [([("2026-13", 1)], "month"), ([(1, 1), ("2026-01-01", 2)], "none"), ([(1, float("nan"))], "none")])
def test_invalid_input_is_rejected(pairs, grain):
    with pytest.raises((ValueError, ValidationError)):
        run(pairs, grain=grain)
