"""Named metrics a dataset supports without guessing."""
from __future__ import annotations

from dataclasses import dataclass, field

from agent.models import DataProfile
from exploration import heuristics as names
from exploration.initial import _contracts
from exploration.models import Metric
from exploration.proposals import Candidate


@dataclass(frozen=True)
class MetricCatalog:
    metrics: dict[str, Metric] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)  # id -> why it needs a user


def build_catalog(profile: DataProfile, table: str) -> MetricCatalog:
    """`revenue`, `orders` and `revenue_per_order`, only when unambiguous."""
    numeric = ("integer", "float")
    quantity = names.matching(profile, names._QUANTITY, numeric)
    price = names.matching(profile, names._PRICE, numeric)
    totals = names.matching(profile, names._REVENUE, numeric)
    orders = names.matching(profile, names._ORDER)
    expressions = [(q, p) for q in quantity for p in price] + [(t, None) for t in totals]
    metrics, problems = {}, {}

    def add(key, label, kind, column, times=None, per=None):
        candidate = Candidate(title=label, metric_name=label, metric=kind, column=column,
                              times_column=times, denominator_column=per, dimension=None,
                              bucket="none", chart="kpi")
        metrics[key] = _contracts(candidate, table)[0][0].model_copy(update={"id": key})

    revenue_problem = order_problem = None
    if len(expressions) != 1:
        options = ", ".join(" x ".join(filter(None, e)) for e in expressions)
        revenue_problem = (f"Which column is revenue: {options}?" if expressions
                           else "The dataset has no revenue columns.")
    if len(orders) != 1:
        order_problem = (f"Which column identifies an order: {', '.join(orders)}?" if orders
                         else "The dataset has no order identifier.")
    if revenue_problem:
        problems["revenue"] = revenue_problem
    else:
        add("revenue", "Revenue", "sum", *expressions[0])
    if order_problem:
        problems["orders"] = order_problem
    else:
        add("orders", "Orders", "count_distinct", orders[0])
    if revenue_problem or order_problem:
        problems["revenue_per_order"] = revenue_problem or order_problem
    else:
        add("revenue_per_order", "Revenue per order", "ratio", *expressions[0], per=orders[0])
    return MetricCatalog(metrics, problems)
