"""Read access to a session's SQLite data, and how it is built."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from exploration.errors import QueryRejected, QueryTimeout, ResultTooLarge

TABLE = "data"
_SQL_TYPES = {"integer": "INTEGER", "float": "REAL", "boolean": "INTEGER",
              "string": "TEXT", "datetime": "TEXT"}


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


_FUNCTIONS = {"sum", "avg", "min", "max", "count", "strftime", "date", "datetime", "nullif"}


def _authorize(tables, action, first, second) -> int:
    allowed = (action == sqlite3.SQLITE_SELECT
               or (action == sqlite3.SQLITE_READ and first in tables)
               or (action == sqlite3.SQLITE_FUNCTION and second.lower() in _FUNCTIONS))
    return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY


def build_database(path: Path, names: list[str], types: list[str], columns: list[list],
                   table: str = TABLE) -> None:
    """Add the typed columns to the database as one table, in file order."""
    schema = ", ".join(f"{quote(n)} {_SQL_TYPES[t]}" for n, t in zip(names, types))
    marks = ", ".join("?" * len(names))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"CREATE TABLE {quote(table)} ({schema})")
        conn.executemany(f"INSERT INTO {quote(table)} VALUES ({marks})", zip(*columns))


class DataSource:
    """Read-only, allowlisted and bounded queries, one connection per call."""

    def __init__(self, path: Path, max_page_rows: int, *, timeout_seconds: float = 10.0,
                 max_rows: int = 100_000, max_bytes: int = 50_000_000,
                 table: str = TABLE):
        self._table = table  # readable unless a query names others
        self.path = Path(path)
        self._max_page_rows = max_page_rows
        self._timeout, self._max_rows, self._max_bytes = timeout_seconds, max_rows, max_bytes

    def query(self, sql: str, params: tuple = (),
              tables: tuple[str, ...] = ()) -> tuple[tuple[str, ...], list[tuple]]:
        """Column names and every result row, or an explicit error."""
        allowed = frozenset(tables or (self._table,))
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.set_authorizer(
                lambda action, first, second, *_: _authorize(allowed, action, first, second))
            deadline = time.monotonic() + self._timeout
            conn.set_progress_handler(lambda: time.monotonic() >= deadline, 100)
            try:
                cursor = conn.execute(sql, params)
                if cursor.description is None:
                    raise QueryRejected("only SELECT statements are allowed")
                return tuple(d[0] for d in cursor.description), self._fetch(cursor)
            except (sqlite3.Error, sqlite3.Warning) as exc:
                message = str(exc)
                if "interrupted" in message:
                    raise QueryTimeout(f"query exceeded {self._timeout} seconds") from exc
                if any(t in message for t in ("not authorized", "prohibited",
                                              "one statement at a time")):
                    raise QueryRejected(message) from exc
                raise

    def _fetch(self, cursor) -> list[tuple]:
        rows, size = [], 0
        for row in cursor:
            rows.append(row)
            size += sum(len(v) if isinstance(v, (str, bytes)) else 8 for v in row)
            if len(rows) > self._max_rows or size > self._max_bytes:
                raise ResultTooLarge(f"result exceeds {self._max_rows} rows or "
                                     f"{self._max_bytes} bytes; narrow the question")
        return rows

    def page(self, table: str, offset: int, limit: int) -> list[tuple]:
        """Rows of a table in file order; `limit` is capped."""
        if offset < 0 or limit < 0:
            raise ValueError("offset and limit must not be negative")
        # A plain scan is in file order; "ORDER BY rowid" would read a column of that name.
        return self.query(f"SELECT * FROM {quote(table)} LIMIT ? OFFSET ?",
                          (min(limit, self._max_page_rows), offset))[1]
