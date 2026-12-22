"""SQLite connections and versioned schema for the exploration repository."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from exploration.errors import SchemaVersionError

# One tuple of statements per schema version; append to migrate, never edit.
MIGRATIONS: tuple[tuple[str, ...], ...] = ((
    """CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY,
        dataset TEXT NOT NULL,
        source_path TEXT,
        current_analysis_id TEXT,
        revision INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE analyses (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        analysis_id TEXT NOT NULL,
        parent_id TEXT,
        payload TEXT NOT NULL,
        title TEXT NOT NULL,
        saved INTEGER NOT NULL DEFAULT 0,
        UNIQUE (session_id, analysis_id),
        FOREIGN KEY (session_id, parent_id) REFERENCES analyses(session_id, analysis_id))""",
    """CREATE TRIGGER analyses_immutable
        BEFORE UPDATE OF session_id, analysis_id, parent_id, payload ON analyses
        BEGIN SELECT RAISE(ABORT, 'analysis payloads are immutable'); END""",
    """CREATE TABLE runs (
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        request_id TEXT NOT NULL,
        status TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY (session_id, request_id))""",
), (
    """CREATE TABLE relationship_models (
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        version INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY (session_id, version))""",
))


class Database:
    """Opens one connection per operation, so it is safe across threads."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def transaction(self, *, write: bool = False):
        """Yield a connection; commit on success, roll back on error, always close."""
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()

    def _migrate(self) -> None:
        with self.transaction(write=True) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise SchemaVersionError(
                    f"{self.path} has schema v{version}; this application supports "
                    f"up to v{len(MIGRATIONS)}")
            for statements in MIGRATIONS[version:]:
                for statement in statements:
                    conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
