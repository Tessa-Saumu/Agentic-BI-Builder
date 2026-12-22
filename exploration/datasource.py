"""Read access to a session's SQLite data, and how it is built."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

TABLE = "data"
_SQL_TYPES = {"integer": "INTEGER", "float": "REAL", "boolean": "INTEGER",
              "string": "TEXT", "datetime": "TEXT"}


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_database(path: Path, names: list[str], types: list[str], columns: list[list]) -> None:
    """Write the typed columns to a new database as table `data`, in file order."""
    schema = ", ".join(f"{quote(n)} {_SQL_TYPES[t]}" for n, t in zip(names, types))
    marks = ", ".join("?" * len(names))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"CREATE TABLE {TABLE} ({schema})")
        conn.executemany(f"INSERT INTO {TABLE} VALUES ({marks})", zip(*columns))


class DataSource:
    """Read-only queries, one connection per call."""

    def __init__(self, path: Path, max_page_rows: int):
        self.path = Path(path)
        self._max_page_rows = max_page_rows

    def query(self, sql: str, params: tuple = ()) -> tuple[tuple[str, ...], list[tuple]]:
        """Column names and every result row."""
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            cursor = conn.execute(sql, params)
            return tuple(d[0] for d in cursor.description), cursor.fetchall()

    def page(self, table: str, offset: int, limit: int) -> list[tuple]:
        """Rows of a table in file order; `limit` is capped."""
        if offset < 0 or limit < 0:
            raise ValueError("offset and limit must not be negative")
        return self.query(f"SELECT * FROM {quote(table)} ORDER BY rowid LIMIT ? OFFSET ?",
                          (min(limit, self._max_page_rows), offset))[1]
