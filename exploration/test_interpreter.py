"""Deterministic stand-in for the model, used by `--test-backend` and tests."""
from __future__ import annotations

import json
import re

from exploration.intent import Intent, Operation

_COUNTRIES = {"uk": "United Kingdom", "germany": "Germany", "france": "France"}


def _operation(op: str, **values) -> Operation:
    return Operation(**{**dict.fromkeys(Operation.model_fields), "op": op, **values})


def keyword_caller(system_prompt: str, user_content: str) -> Intent:
    """Understand a few fixed phrases; ask for clarification otherwise."""
    data, _, request = user_content.partition("\n</data>\n\nUser request: ")
    fields = [c["field"] for c in json.loads(data.removeprefix("<data>\n"))["schema"]]
    words = set(re.findall(r"\w+", request.lower()))
    operations = []
    compare = "compare" in words
    country = next((f for f in fields if "country" in f.lower()), None)
    for key, value in _COUNTRIES.items():
        if key in words and country and compare:
            operations.append(_operation("set_comparison", field=country, values=[value]))
        elif key in words and country:
            operations.append(_operation("set_filter", field=country, operator="eq",
                                         values=[value]))
    if "per order" in request.lower():
        operations.append(_operation("replace_metric", metric={
            "catalog_id": "revenue_per_order", "kind": None, "column": None,
            "times_column": None}))
    for chart in ("line", "bar", "table"):
        if chart in words:
            operations.append(_operation("set_chart", chart=chart))
    for mode in ("trend", "anomaly"):
        if mode in words or (mode == "anomaly" and "anomalies" in words):
            operations.append(_operation("set_mode", mode=mode))
    return Intent(outcome="operations" if operations else "clarification",
                  message=None if operations else "What would you like to change?",
                  operations=operations)
