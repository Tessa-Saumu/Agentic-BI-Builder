"""Run a planned query against a session's read-only data and store the result."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Callable

from exploration.datasource import DataSource
from exploration.errors import QueryError, QueryRejected
from exploration.models import DatasetState, ExecutedQuery, ResultReference
from exploration.planner import Plan
from exploration.results import ResultStore

Repairer = Callable[[str, str], str]  # (sql, error message) -> corrected sql

_TOKEN = re.compile(r"\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'|\w+|\|\||<>|<=|>=|\S")


@dataclass(frozen=True)
class QueryResult:
    query: ExecutedQuery  # what actually ran
    reference: ResultReference
    rows: tuple[tuple, ...]

    @property
    def empty(self) -> bool:
        return not self.rows


def execute(data: DataSource, plan: Plan) -> list[tuple]:
    """Every result row, checked against the planned columns."""
    return _rows(data, plan.query, plan)


def run_query(data: DataSource, results: ResultStore, session_id: str, dataset: DatasetState,
              plan: Plan, repair: Repairer | None = None) -> QueryResult:
    """Execute, repairing at most once, and store only a complete valid result."""
    query = plan.query
    try:
        rows = _rows(data, query, plan)
    except sqlite3.Error as exc:  # rejections, timeouts and limits are not repaired
        if repair is None:
            raise QueryError(str(exc)) from exc
        query = ExecutedQuery(sql=repair(query.sql, str(exc)), params=query.params)
        if _meaning(query.sql) != _meaning(plan.query.sql):
            raise QueryRejected("the repaired query changes the requested analysis") from exc
        try:
            rows = _rows(data, query, plan)
        except sqlite3.Error as again:
            raise QueryError(str(again)) from again
    try:
        reference = results.save(session_id, dataset, query.sql, query.params,
                                 plan.columns, rows)
    except ValueError as exc:
        raise QueryError(f"result does not match its schema: {exc}") from exc
    return QueryResult(query, reference, tuple(rows))


def _rows(data: DataSource, query: ExecutedQuery, plan: Plan) -> list[tuple]:
    names, rows = data.query(query.sql, query.params, plan.tables)
    if names != tuple(c.name for c in plan.columns):
        raise QueryRejected("query result does not match the planned columns")
    return rows


def _meaning(sql: str) -> list[str]:
    """Tokens that must survive a repair: all but layout, keyword case and a final ';'."""
    tokens = [t if t[0] in "\"'" else t.upper() for t in _TOKEN.findall(sql)]
    return tokens[:-1] if tokens[-1:] == [";"] else tokens
