"""Cross-table follow-ups on the relational fixture, with hand-calculated numbers.

Lines: O1 P1 20, O1 P2 25, O2 P1 30, O3 P3 40, O3 P1 10, O4 P2 50 = 175 over 4 orders.
Kenya is C1 and C3 (O1, O3, O4 = 145); South Africa is C2 (O2 = 30).
"""
import time
from pathlib import Path

import pytest

from exploration.__main__ import build_service
from exploration.catalog import build_catalog
from exploration.contracts import TransitionRequest
from exploration.datasource import DataSource
from exploration.errors import QueryRejected
from exploration.execution import execute
from exploration.heuristics import fallback_proposer
from exploration.models import Dimension, FieldRef, Filter, Metric
from exploration.planner import plan_query
from exploration.test_interpreter import keyword_caller

FIXTURE = Path(__file__).parent / "fixtures" / "relational"
TABLES = ("orders", "customers", "products", "countries")
CUSTOMER = "orders.customer_id->customers.customer_id"
PRODUCT = "orders.product_id->products.product_id"
COUNTRY = "customers.country_code->countries.country_code"


def done(service, job):
    for _ in range(400):
        status = service.job(job.session_id, job.request_id)
        if status.status in ("succeeded", "failed"):
            return status
        time.sleep(0.025)
    raise AssertionError("job did not finish")


class App:
    def __init__(self, root, confirm=(CUSTOMER, PRODUCT, COUNTRY), **replaced):
        files = [(f"{t}.csv", replaced.get(t) or (FIXTURE / f"{t}.csv").read_bytes())
                 for t in TABLES]
        self.service = build_service(root, fallback_proposer, keyword_caller)
        job = self.service.upload(*files[0], more=files[1:])
        self.sid = done(self.service, job).session_id
        self.repository = self.service._repository
        for relationship in confirm:
            self.decide(relationship, "confirmed")
        self.root = next(n.analysis_id for n in self.view().analyses
                         if n.title == "Revenue by month")
        self.count = 0

    def decide(self, relationship, status):
        version = self.service.relationships(self.sid).version
        self.service.decide_relationship(self.sid, relationship, status, version)

    def view(self):
        return self.service.session(self.sid)

    def ask(self, parent, message):
        self.count += 1
        return done(self.service, self.service.transition(TransitionRequest(
            session_id=self.sid, parent_analysis_id=parent, message=message,
            request_id=f"r{self.count}", expected_revision=self.view().revision)))

    def child(self, parent, message):
        result = self.ask(parent, message).result
        assert result["status"] == "succeeded", result
        return self.repository.get_analysis(self.sid, result["analysis_id"])

    def rows(self, analysis):
        return [tuple(r) for r in
                self.service.analysis(self.sid, analysis.analysis_id).rows]

    @property
    def loaded(self):
        return self.service._ingestion.load(self.sid)

    def plan(self, metric="revenue", by=(), where=()):
        loaded = self.loaded
        metrics = build_catalog(loaded.profile, "orders").metrics
        return plan_query(
            loaded.dataset, (metrics[metric],) if isinstance(metric, str) else (metric,),
            tuple(Dimension(field=ref(f)) for f in by), filters=where,
            relationships=self.service.relationships(self.sid))

    def run(self, *args, **kwargs):
        return execute(self.loaded.data, self.plan(*args, **kwargs))


def ref(name):
    table, column = name.split(".")
    return FieldRef(table=table, column=column)


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def test_country_filter_then_product_comparison_journey(app):
    kenya = app.child(app.root, "only Kenya")
    assert app.rows(kenya) == [("2026-01", 45), ("2026-02", 50), ("2026-03", 50)]
    products = app.child(kenya.analysis_id, "compare products")
    assert sorted(app.rows(products)) == [("Chair", 40), ("Lamp", 75), ("Pen", 30)]
    assert products.filters == kenya.filters
    assert set(products.relationship_ids) == {CUSTOMER, COUNTRY, PRODUCT}
    assert products.relationship_model_version == app.service.relationships(app.sid).version
    assert 'LEFT JOIN "products"' in products.query.sql
    assert app.repository.get_analysis(app.sid, app.root).relationship_ids == ()


@pytest.mark.parametrize("by", [(), ("countries.country_name",), ("products.product_name",),
                                ("products.category",)])
def test_totals_and_distinct_orders_are_not_inflated(app, by):
    assert sum(r[-1] for r in app.run(by=by)) == 175


def test_order_counts_and_ratio_per_country(app):
    by = ("countries.country_name",)
    assert app.run("orders") == [(4,)]
    assert app.run("orders", by) == [("Kenya", 3), ("South Africa", 1)]
    assert app.run("revenue_per_order", by) == [("Kenya", 145 / 3), ("South Africa", 30.0)]
    assert app.run("revenue_per_order") == [(175 / 4,)]


def test_equal_column_names_from_two_tables_do_not_collide(app):
    plan = app.plan(by=("customers.country_code", "countries.country_code"))
    assert [c.name for c in plan.columns] == [
        "customers_country_code", "countries_country_code", "revenue"]
    assert execute(app.loaded.data, plan) == [("KE", "KE", 145), ("ZA", "ZA", 30)]


def test_unmatched_and_empty_keys_stay_visible(tmp_path):
    customers = b"customer_id,customer_name,country_code\nC1,Amina,KE\nC2,Ben,\n"
    app = App(tmp_path, customers=customers)
    # C2 has no country and C3 is not a customer at all: both fall in the null group.
    assert sorted(app.run(by=("countries.country_name",)), key=str) == [("Kenya", 95),
                                                                       (None, 80)]


def test_value_aliases_resolve_on_a_dimension_table(tmp_path):
    countries = b"country_code,country_name\nKE,United Kingdom\nZA,South Africa\n"
    app = App(tmp_path, countries=countries)
    assert app.child(app.root, "only the UK").filters[0].value == "United Kingdom"


def test_comparison_trend_and_anomaly_over_joined_results(app):
    compared = app.child(app.root, "compare Kenya")
    assert compared.comparison and compared.relationship_ids == (CUSTOMER, COUNTRY)
    assert app.rows(compared)[0][:3] == ("2026-01", 45, 75)
    kenya = app.child(app.root, "only Kenya")
    for mode in ("trend", "anomaly"):
        analysed = app.child(kenya.analysis_id, mode)
        assert analysed.tool_runs[-1].tool == mode
        assert analysed.relationship_ids == (CUSTOMER, COUNTRY)


def test_chart_change_keeps_the_recorded_context(app):
    kenya = app.child(app.root, "only Kenya")
    app.decide(COUNTRY, "rejected")
    table = app.child(kenya.analysis_id, "table")
    assert (table.relationship_ids, table.relationship_model_version) == (
        kenya.relationship_ids, kenya.relationship_model_version)


@pytest.mark.parametrize("confirm, message", [
    ((), "Confirm the relationship"), ((CUSTOMER, PRODUCT), COUNTRY)])
def test_missing_relationship_asks_and_leaves_the_parent(tmp_path, confirm, message):
    app = App(tmp_path, confirm=confirm)
    before = app.view()
    result = app.ask(app.root, "only Kenya").result
    assert result["status"] == "clarification" and message in result["message"]
    after = app.view()
    assert after.analyses == before.analyses and after.revision == before.revision


def test_duplicate_dimension_keys_are_never_joined(tmp_path):
    customers = (FIXTURE / "customers.csv").read_bytes() + b"C1,Again,ZA\n"
    app = App(tmp_path, confirm=(PRODUCT,), customers=customers)
    with pytest.raises(ValueError, match="No confirmed relationship.*duplicate"):
        app.run(by=("customers.customer_name",))
    assert app.run() == [(175,)]


def test_fanout_and_mixed_table_metrics_are_rejected(app):
    customers = Metric(id="customers", name="Customers", kind="count_distinct", grain="row",
                       expression={"kind": "column", "field": {"table": "customers", "column": "customer_id"}})
    assert app.run(customers, ("countries.country_name",)) == [("Kenya", 2),
                                                               ("South Africa", 1)]
    with pytest.raises(ValueError, match="inflate"):
        app.run(customers, ("orders.order_id",))
    def part(name, kind, field):
        table, column = field.split(".")
        return {"id": name, "name": name, "kind": kind, "grain": "row", "expression": {
            "kind": "column", "field": {"table": table, "column": column}}}

    mixed = Metric(id="mixed", name="Mixed", kind="ratio", grain="row",
                   numerator=part("n", "sum", "orders.quantity"),
                   denominator=part("d", "count_distinct", "customers.customer_id"))
    with pytest.raises(ValueError, match="one table"):
        app.run(mixed)


def test_many_to_many_is_explained_and_not_joined(tmp_path):
    products = b"product_name,category,customer_id\nPen,stationery,C1\nLamp,home,C1\n"
    app = App(tmp_path, confirm=(CUSTOMER,), products=products)
    with pytest.raises(ValueError, match="many-to-many"):
        app.run(by=("products.category",))


def test_ambiguous_paths_and_many_to_many_are_rejected(app):
    model = app.service.relationships(app.sid)
    direct = next(r for r in model.relationships if r.id == PRODUCT)
    second = direct.model_copy(update={
        "id": "extra", "from_field": ref("customers.customer_id"),
        "to_field": ref("products.product_id")})
    ambiguous = model.model_copy(update={"relationships": (*model.relationships, second)})
    metric = build_catalog(app.loaded.profile, "orders").metrics["revenue"]
    with pytest.raises(ValueError, match="More than one confirmed path"):
        plan_query(app.loaded.dataset, (metric,), (Dimension(field=ref("products.category")),),
                   relationships=ambiguous)


def test_only_the_planned_tables_are_readable(app):
    plan = app.plan(where=(Filter(field=ref("countries.country_name"), op="eq",
                                  value="Kenya"),))
    assert plan.tables == ("orders", "customers", "countries")
    data: DataSource = app.loaded.data
    with pytest.raises(QueryRejected):
        data.query('SELECT * FROM "products"', tables=plan.tables)
    with pytest.raises(QueryRejected):
        data.query('SELECT * FROM "customers"')
