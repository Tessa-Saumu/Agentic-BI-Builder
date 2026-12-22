"""Exploration state models: lineage, immutability, validation, round trips."""
import pytest
from pydantic import ValidationError

from exploration.models import (
    Analysis, Anomaly, Cohort, ColumnOperand, ColumnSchema, Comparison, DatasetState,
    Dimension, ExecutedQuery, ExplorationSession, ExportSelection, FieldRef, Filter,
    Metric, ProductOperand, ResultColumn, ResultReference, Sort, StateTransition,
    TableSchema, Trend, VisualizationRef,
)


def f(column):
    return FieldRef(table="sales", column=column)


DATASET = DatasetState(
    dataset_id="d1", source_fingerprint="abc",
    tables=(TableSchema(name="sales", columns=tuple(
        ColumnSchema(name=n, type=t) for n, t in [
            ("qty", "integer"), ("price", "float"), ("order_id", "string"),
            ("country", "string"), ("date", "datetime")])),),
)
REVENUE = Metric(id="m_rev", name="Revenue", kind="sum", grain="order line", unit="GBP",
                 expression=ProductOperand(left=f("qty"), right=f("price")))
ORDERS = Metric(id="m_orders", name="Orders", kind="count_distinct", grain="order",
                expression=ColumnOperand(field=f("order_id")))
PER_ORDER = Metric(id="m_rpo", name="Revenue per order", kind="ratio", grain="order",
                   unit="GBP", numerator=REVENUE, denominator=ORDERS)
UK = Filter(field=f("country"), op="eq", value="UK")


def analysis(analysis_id, parent=None, **changes):
    values = dict(
        analysis_id=analysis_id, session_id="s1", dataset_id="d1", dataset_version=1,
        parent_id=parent, question="q", metrics=(REVENUE,),
        query=ExecutedQuery(sql="SELECT 1 WHERE country = ?", params=("UK",)),
        result=ResultReference(
            result_id=f"r-{analysis_id}", dataset_id="d1", dataset_version=1,
            source_fingerprint="abc", query_hash="h", checksum="c", row_count=1,
            columns=(ResultColumn(name="revenue", type="float"),)),
        visualization=VisualizationRef(type="kpi"),
    )
    return Analysis(**{**values, **changes})


def chain():
    session = ExplorationSession(session_id="s1", dataset=DATASET)
    for item in (analysis("a1"), analysis("a2", "a1", filters=(UK,)),
                 analysis("a3", "a2", filters=(UK,), metrics=(PER_ORDER,))):
        session = session.with_analysis(item, "Revenue")
    return session


def test_lineage_round_trips_with_context():
    session = chain()
    loaded = ExplorationSession.model_validate_json(session.model_dump_json())
    assert loaded == session
    assert [(a.analysis_id, a.parent_id) for a in loaded.analyses] == [
        ("a1", None), ("a2", "a1"), ("a3", "a2")]
    last = loaded.analyses[-1]
    assert last.filters == (UK,) and last.metrics[0].denominator.kind == "count_distinct"
    assert last.metrics[0].zero_policy == "null" and last.query.params == ("UK",)


def test_modes_round_trip():
    by_month = (Dimension(field=f("date"), bucket="month"),)
    comparison = Comparison(
        left=Cohort(label="UK", filters=(UK,)),
        right=Cohort(label="DE", filters=(Filter(field=f("country"), op="eq", value="DE"),)))
    for mode, compared in ((Trend(), None), (Anomaly(), None), (Trend(), comparison),
                           (Anomaly(), comparison)):
        item = analysis("a1", dimensions=by_month, mode=mode, comparison=compared,
                        sorts=(Sort(by="m_rev"),),
                        filters=(Filter(field=f("date"), op="gte", value="2026-01-01"),))
        item.check(DATASET)
        assert Analysis.model_validate_json(item.model_dump_json()) == item


def test_shared_title_keeps_identity_and_metadata_is_separate():
    session = chain()
    assert session.meta["a1"].title == session.meta["a2"].title
    assert session.analyses[0].analysis_id != session.analyses[1].analysis_id
    before = session.analyses[0].model_dump()
    selected = session.select("a1")
    selected.meta["a1"].title, selected.meta["a1"].saved = "Renamed", True
    assert session.meta["a1"].title == "Revenue" and session.current_analysis_id == "a3"
    assert selected.analyses[0].model_dump() == before


def test_child_cannot_mutate_parent():
    parent = analysis("a1", filters=(UK,))
    before = parent.model_dump()
    child = parent.model_copy(update={"analysis_id": "a2", "parent_id": "a1",
                                      "filters": parent.filters + (UK,)})
    assert parent.model_dump() == before and len(child.filters) == 2
    with pytest.raises(ValidationError):
        parent.filters[0].value = "DE"
    with pytest.raises(ValidationError):
        parent.metrics = ()
    with pytest.raises(AttributeError):
        parent.filters.append(UK)


@pytest.mark.parametrize("changes,message", [
    ({"session_id": "other"}, "cross-session"),
    ({"dataset_version": 2, "result": analysis("x").result.model_copy(
        update={"dataset_version": 2})}, "dataset version mismatch"),
    ({"parent_id": "missing"}, "not an earlier analysis"),
])
def test_invalid_references(changes, message):
    with pytest.raises(ValidationError, match=message):
        chain().with_analysis(analysis("a4", **changes), "t")


@pytest.mark.parametrize("changes,message", [
    ({"metrics": (Metric(id="m", name="m", kind="sum", grain="row",
                         expression=ColumnOperand(field=f("country"))),)}, "cannot sum string"),
    ({"filters": (Filter(field=f("country"), op="gt", value="A"),)}, "invalid for string"),
    ({"filters": (Filter(field=f("qty"), op="eq", value="1"),)}, "does not match column type integer"),
    ({"filters": (Filter(field=f("nope"), op="eq", value=1),)}, "unknown field sales.nope"),
    ({"dimensions": (Dimension(field=f("country"), bucket="month"),)}, "datetime column"),
])
def test_incompatible_types(changes, message):
    with pytest.raises(ValidationError, match=message):
        chain().with_analysis(analysis("a4", **changes), "t")


@pytest.mark.parametrize("build", [
    lambda: Filter(field=f("qty"), op="between", value=(1,)),
    lambda: Metric(id="r", name="r", kind="ratio", grain="order", numerator=REVENUE),
    lambda: Metric(id="s", name="s", kind="sum", grain="row", expression="SUM(qty)"),
    lambda: analysis("a1", mode=Trend()),
    lambda: analysis("a1", mode={"kind": "forecast"}),
    lambda: analysis("a1", mode={"kind": "comparison"}),
    lambda: analysis("a1", sorts=(Sort(by="unknown"),)),
    lambda: analysis("a1", relationship_ids=("rel",)),
    lambda: analysis("a1", surprise=1),
    lambda: analysis("a1", schema_version=2),
    lambda: VisualizationRef(type="kpi", spec_json="[]"),
])
def test_invalid_combinations(build):
    with pytest.raises(ValidationError):
        build()


def test_transition_is_not_a_completed_analysis():
    base = dict(transition_id="t", request_id="r", session_id="s1", expected_revision=0)
    assert StateTransition(**base).analysis_id is None
    assert StateTransition(**base, status="succeeded", analysis_id="a1")
    for bad in ({"status": "failed"}, {"status": "failed", "message": "x", "analysis_id": "a"},
                {"status": "succeeded"}):
        with pytest.raises(ValidationError):
            StateTransition(**base, **bad)


def test_export_selection():
    base = dict(session_id="s1", dataset_id="d1", dataset_version=1, report_title="R")
    selection = ExportSelection(**base, analysis_ids=("a3", "a1"))
    chain().check_selection(selection)
    assert ExportSelection.model_validate_json(selection.model_dump_json()) == selection
    with pytest.raises(ValueError, match="unknown analyses"):
        chain().check_selection(ExportSelection(**base, analysis_ids=("zz",)))
    with pytest.raises(ValueError, match="another session"):
        chain().check_selection(selection.model_copy(update={"session_id": "s2"}))
    for ids in ((), ("a1", "a1")):
        with pytest.raises(ValidationError):
            ExportSelection(**base, analysis_ids=ids)


def test_independent_default_state():
    one, two = (ExplorationSession(session_id=i, dataset=DATASET) for i in ("s1", "s2"))
    assert one.meta is not two.meta and one.analyses == () and one.revision == 0
