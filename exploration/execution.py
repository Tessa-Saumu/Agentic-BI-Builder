"""Run a planned query against a session's read-only data."""
from __future__ import annotations

from exploration.datasource import DataSource
from exploration.planner import Plan


def execute(data: DataSource, plan: Plan) -> list[tuple]:
    """Every result row, checked against the planned columns."""
    names, rows = data.query(plan.query.sql, plan.query.params)
    if names != tuple(c.name for c in plan.columns):
        raise ValueError("query result does not match the planned columns")
    return rows
