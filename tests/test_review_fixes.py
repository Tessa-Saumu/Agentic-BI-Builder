"""Regressions found in review of the V2 stack, driven through the real service."""
import pytest

from exploration.intent import Intent
from tests.test_exploration_graph import App


def op(name, **values):
    keys = ("field", "operator", "values", "metric", "dimensions", "direction", "chart", "mode")
    return {**dict.fromkeys(keys), "op": name, **values}


def metric(kind, column, times=None):
    return op("replace_metric", metric={"catalog_id": None, "kind": kind, "column": column,
                                        "times_column": times})


def by(*fields):
    return op("set_dimensions", dimensions=[{"field": f, "bucket": b} for f, b in fields])


MONTH = ("order_date", "month")
SALES = ("order_id,order_date,country,quantity,unit_price,Sales (USD)\n" + "".join(
    f"O{i},2026-{i % 3 + 1:02d}-01,{('United Kingdom', 'Germany', 'France')[i % 3 - i % 2]},"
    f"{i % 4 + 1},10,{i}\n" for i in range(24))).encode()


class Session:
    def __init__(self, root, monkeypatch, data=SALES):
        monkeypatch.setattr("tests.test_exploration_graph.SALES", data)
        self.app = App(root)
        self.operations = []
        self.app.service._transition._caller = lambda system, user: Intent(
            outcome="operations", message=None, operations=self.operations)

    def ask(self, parent, *operations):
        self.operations = list(operations)
        return self.app.ask(parent, "change").result

    def child(self, parent, *operations):
        result = self.ask(parent, *operations)
        assert result["status"] == "succeeded", result
        return self.app.analysis(result["analysis_id"])


@pytest.fixture
def session(tmp_path, monkeypatch):
    return Session(tmp_path, monkeypatch)


def test_a_value_sorted_chart_can_become_a_line(session):
    ranked = session.child(session.app.root_id, by(("country", "none")),
                           op("set_sort", direction="desc"))
    line = session.child(ranked.analysis_id, by(MONTH), op("set_chart", chart="line"))
    assert (line.visualization.type, line.sorts) == ("line", ())
    assert session.child(line.analysis_id, op("set_sort", direction="desc")
                         ).visualization.type == "bar"


def test_comparison_labels_keep_the_operator_and_removal_restores_the_filter(session):
    others = session.child(session.app.root_id, op(
        "set_filter", field="country", operator="ne", values=["United Kingdom"]))
    compared = session.child(others.analysis_id, op(
        "set_comparison", field="country", values=["Germany"]))
    assert compared.comparison.left.label == "not United Kingdom"
    restored = session.child(compared.analysis_id, op("remove_comparison"))
    assert restored.filters == others.filters


def test_column_names_with_punctuation_can_be_compared(session):
    total = session.child(session.app.root_id, metric("sum", "Sales (USD)"))
    session.child(total.analysis_id, op(
        "set_comparison", field="country", values=["Germany", "France"]))


def test_product_metrics_name_both_columns(session):
    result = session.child(session.app.root_id, metric("avg", "quantity", "unit_price"))
    assert result.metrics[0].name == "avg of quantity x unit_price"


@pytest.mark.parametrize("operation", [
    op("set_filter", field="quantity", operator="gt", values=["2.5"]),
    op("set_filter", field="quantity", operator="between", values=["1"]),
    op("set_filter", field="order_date", operator="gte", values=["20260301"])])
def test_unusable_filter_values_give_a_plain_answer(session, operation):
    result = session.ask(session.app.root_id, operation)
    assert result["status"] != "succeeded" and "\n" not in result["message"]
    assert "literal" not in result["message"]
