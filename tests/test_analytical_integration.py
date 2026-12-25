"""Follow-ups that run the comparison, trend and anomaly tools, with hand-checked numbers."""
import json

import pytest

from exploration.visualization import from_ref
from tests.test_exploration_graph import App

# One order per country and month; UK January has two lines of one order.
UK = (12, 14, 16, 18, 100)
GERMANY = (20, 22, 20, 22, 20, 22)


def sales() -> bytes:
    rows = ["order_id,order_date,country,quantity,unit_price",
            "U1,2026-01-01,United Kingdom,1,6", "U1,2026-01-01,United Kingdom,1,4"]
    rows += [f"U{m},2026-{m:02d}-01,United Kingdom,1,{v}" for m, v in enumerate(UK, 2)]
    rows += [f"G{m},2026-{m:02d}-02,Germany,1,{v}" for m, v in enumerate(GERMANY, 1)]
    return ("\n".join(rows) + "\n").encode()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.test_exploration_graph.SALES", sales())
    return App(tmp_path)


def child(app, parent, message):
    outcome = app.ask(parent, message).result
    assert outcome["status"] == "succeeded", outcome
    return app.analysis(outcome["analysis_id"])


def rows_of(app, analysis):
    dataset = app.repository.get_session(app.sid).dataset
    return app.service._results.rows(app.sid, analysis.result, dataset)


def compared(app):
    uk = child(app, app.root_id, "only the UK")
    per_order = child(app, uk.analysis_id, "revenue per order")
    return per_order, child(app, per_order.analysis_id, "compare with Germany")


def test_comparison_aligns_both_cohorts_and_records_both_queries(app):
    per_order, result = compared(app)
    assert result.parent_id == per_order.analysis_id
    assert [c.name for c in result.result.columns][1:] == [
        "revenue_per_order__United Kingdom", "revenue_per_order__Germany",
        "absolute_change", "relative_change", "status"]
    rows = rows_of(app, result)
    assert tuple(rows[0]) == ("2026-01", 10, 20, -10, -0.5, "ok")
    assert tuple(rows[5][:4]) == ("2026-06", 100, 22, 78)
    (run,) = result.tool_runs
    assert (run.tool, run.version) == ("comparison", "1.0")
    assert [q.params[-1] for q in run.queries] == ["United Kingdom", "Germany"]
    spec = from_ref(result.visualization)
    assert spec.type == "line" and len(spec.measures) == 2


def test_trend_and_anomaly_keep_cohorts_filters_and_parent(app):
    per_order, parent = compared(app)
    trend = child(app, parent.analysis_id, "show the trend")
    anomalies = child(app, parent.analysis_id, "find anomalies")
    for result in (trend, anomalies):
        assert result.parent_id == parent.analysis_id
        assert (result.comparison, result.filters) == (parent.comparison, parent.filters)
        assert [r.tool for r in result.tool_runs] == ["comparison", result.mode.kind]
        assert len(result.tool_runs[0].queries) == 2

    slopes = {s.name: s.value for s in from_ref(trend.visualization).statistics}
    assert slopes["United Kingdom slope"] == pytest.approx(235 / 17.5)
    assert slopes["Germany slope"] == pytest.approx(3 / 17.5)

    spec = from_ref(anomalies.visualization)
    assert [(a.at, a.series) for a in spec.annotations] == [("2026-06", "United Kingdom")]
    assert json.loads(anomalies.tool_runs[-1].parameters_json)["threshold"] == 3.5
    assert app.analysis(parent.analysis_id) == parent


def test_short_series_is_reported_as_insufficient_not_as_a_finding(app):
    uk = child(app, app.root_id, "only the UK")

    def one_month(system, content):
        from exploration.test_interpreter import keyword_caller
        intent = keyword_caller(system, content + " UK")
        operation = intent.operations[0].model_copy(update={
            "field": "order_date", "operator": "between",
            "values": ["2026-01-01", "2026-01-31"]})
        return intent.model_copy(update={"operations": [operation]})

    outcome = app.graph(caller=one_month)(app.request(uk.analysis_id, "January"))
    result = child(app, outcome["analysis_id"], "find anomalies")
    assert "not assessed (insufficient_data" in result.tool_runs[-1].interpretation[0]
    assert not from_ref(result.visualization).annotations


def test_unordered_dimension_is_unsupported_and_parent_stays_usable(app):
    def by_country(system, content):
        from exploration.test_interpreter import keyword_caller
        intent = keyword_caller(system, content + " table")
        operation = intent.operations[0].model_copy(update={
            "op": "set_dimensions", "chart": None,
            "dimensions": [{"field": "country", "bucket": "none"}]})
        return type(intent).model_validate(
            {**intent.model_dump(), "operations": [operation.model_dump()]})

    outcome = app.graph(caller=by_country)(app.request(app.root_id, "by country"))
    parent = outcome["analysis_id"]
    assert parent, outcome
    count = len(app.view().analyses)
    refused = app.ask(parent, "show the trend").result
    assert refused["status"] == "unsupported" and "ordered dimension" in refused["message"]
    assert len(app.view().analyses) == count
    assert child(app, parent, "as a table").parent_id == parent


def test_filter_on_the_compared_field_is_not_silently_ignored(app):
    _, result = compared(app)
    outcome = app.ask(result.analysis_id, "only the UK").result
    assert outcome["status"] == "clarification" and "comparison" in outcome["message"]


def test_comparison_grouped_by_a_status_column_keeps_both_columns(tmp_path, monkeypatch):
    header, *lines = sales().decode().splitlines()
    text = "\n".join([header + ",status", *(line + ",open" for line in lines)]) + "\n"
    monkeypatch.setattr("tests.test_exploration_graph.SALES", text.encode())
    app = App(tmp_path)

    def group_by_status(system_prompt, user_content):
        from exploration.test_interpreter import _operation
        from exploration.intent import Intent
        return Intent(outcome="operations", message=None, operations=[
            _operation("set_dimensions", dimensions=[{"field": "data.status", "bucket": "none"}]),
            _operation("set_comparison", field="data.country", values=["Germany"])])

    app.service._transition._caller = group_by_status
    result = child(app, app.root_id, "compare by status")
    names = [c.name for c in result.result.columns]
    assert names[0] == "status" and names[-1] == "comparison_status"
