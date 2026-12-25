"""Column roles read from names and types, and a key-free proposer built on them."""
from __future__ import annotations

import re

from agent.models import DataProfile, DomainHypothesis
from exploration.proposals import Candidate, Proposal

_QUANTITY = ("quantity", "qty", "units")
_PRICE = ("unitprice", "price")
_REVENUE = ("revenue", "sales", "total", "totalrevenue", "totalsales")
_ORDER = ("orderid", "orderno", "ordernumber", "invoiceid", "invoiceno", "invoicenumber")
_PREFERRED = ("income", "salary", "satisfaction", "age", "years", "score", "rating")
_ID = re.compile(r"(Id|ID|_id|No|Number|Code)$|^id$")


def matching(profile: DataProfile, names, kinds=None) -> list[str]:
    """Usable columns whose normalised name is in `names`, in priority order."""
    usable = [(re.sub(r"[^a-z0-9]", "", c.lower()), c) for c, p in profile.columns.items()
              if not p.is_all_null and (kinds is None or p.inferred_dtype in kinds)]
    return [c for n in names for normalised, c in usable if normalised == n]


def _named(profile: DataProfile, names, kinds=None) -> str | None:
    return next(iter(matching(profile, names, kinds)), None)


def revenue_columns(profile: DataProfile) -> tuple[str, str | None] | None:
    """(column, multiplier) holding revenue, or None when the data has none."""
    numeric = ("integer", "float")
    quantity, price = _named(profile, _QUANTITY, numeric), _named(profile, _PRICE, numeric)
    if quantity and price:
        return quantity, price
    total = _named(profile, _REVENUE, numeric)
    return (total, None) if total else None


def order_column(profile: DataProfile) -> str | None:
    return _named(profile, _ORDER)


def _candidate(title, name, metric, column, *, times=None, per=None, by=None,
               bucket="none", chart="kpi") -> Candidate:
    return Candidate(title=title, metric_name=name, metric=metric, column=column,
                     times_column=times, denominator_column=per, dimension=by,
                     bucket=bucket, chart=chart)


def fallback_proposer(profile: DataProfile) -> Proposal:
    """Deterministic proposals from the profile alone, for demos and offline use."""
    usable = {c: p for c, p in profile.columns.items() if not p.is_all_null}
    date = next((c for c, p in usable.items() if p.inferred_dtype == "datetime"), None)
    categories = sorted(
        (c for c, p in usable.items()
         if p.inferred_dtype in ("string", "boolean") and 2 <= p.distinct_count <= 50
         and not _ID.search(c)),
        key=lambda c: -usable[c].distinct_count)
    revenue, order = revenue_columns(profile), order_column(profile)
    out: list[Candidate] = []
    if revenue:
        column, times = revenue
        money = {"times": times}
        if date:
            out.append(_candidate("Revenue by month", "Revenue", "sum", column, by=date,
                                  bucket="month", chart="line", **money))
            if order:
                out.append(_candidate("Orders by month", "Orders", "count_distinct", order,
                                      by=date, bucket="month", chart="line"))
        if order:
            out.append(_candidate("Average order value", "Average order value", "ratio",
                                  column, per=order, **money))
        if categories:
            out.append(_candidate(f"Revenue by {categories[0]}", "Revenue", "sum", column,
                                  by=categories[0], chart="bar", **money))
        out.append(_candidate("Total revenue", "Revenue", "sum", column, **money))
    else:
        out = _generic(usable, date, categories)
    domain = "sales" if revenue else "general"
    return Proposal(candidates=out[:5], domain_hypothesis=DomainHypothesis(
        domain=domain, confidence=0.0, reasoning="Inferred from column names without a model."))


def _generic(usable, date, categories) -> list[Candidate]:
    measures = sorted(
        (c for c, p in usable.items() if p.inferred_dtype in ("integer", "float")
         and p.distinct_count > 1 and not _ID.search(c)),
        key=lambda c: next((i for i, w in enumerate(_PREFERRED) if w in c.lower()), 99))
    complete = next((c for c, p in usable.items() if p.null_count == 0), None)
    out = []
    if complete and date:
        out.append(_candidate("Records by month", "Records", "count", complete, by=date,
                              bucket="month", chart="line"))
    if complete and categories:
        out.append(_candidate(f"Records by {categories[0]}", "Records", "count", complete,
                              by=categories[0], chart="bar"))
    for index, measure in enumerate(measures[:2]):
        if categories:
            group = categories[(index + 1) % len(categories)]
            out.append(_candidate(f"Average {measure} by {group}", f"Average {measure}",
                                  "avg", measure, by=group, chart="bar"))
        out.append(_candidate(f"Average {measure}", f"Average {measure}", "avg", measure))
    return out
