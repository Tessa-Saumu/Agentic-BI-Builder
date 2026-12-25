"""Durable exploration history.

Analyses are written once and never updated. Title, saved flag and current
selection are presentation metadata. A result reference is part of its
analysis payload, so both are kept or rolled back together and live as long
as the session database. Source files are owned by the caller; `check_source`
reports when they are missing or changed.
"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Protocol

from exploration.database import Database
from exploration.errors import (Conflict, InvalidParent, NotFound, SourceChanged,
                                SourceMissing, StaleRevision)
from exploration.fingerprint import file_fingerprint
from exploration.models import (Analysis, AnalysisMeta, DatasetState,
                                ExplorationSession, StateTransition)
from exploration.relationships import RelationshipModel

ACTIVE = ("pending", "running")


class ExplorationRepository(Protocol):
    """Storage of sessions. Every record is addressed through its session id."""

    def create_session(self, session_id: str, dataset: DatasetState,
                       source_path: str | Path | None = None,
                       model: RelationshipModel | None = None) -> ExplorationSession: ...
    def get_session(self, session_id: str) -> ExplorationSession: ...
    def list_sessions(self) -> tuple[str, ...]: ...
    def check_source(self, session_id: str) -> None: ...
    def get_analysis(self, session_id: str, analysis_id: str) -> Analysis: ...
    def add_relationship_model(self, session_id: str, model: RelationshipModel) -> None: ...
    def get_relationship_model(self, session_id: str,
                               version: int | None = None) -> RelationshipModel | None: ...
    def add_analysis(self, session_id: str, analysis: Analysis, title: str, *,
                     request_id: str, expected_revision: int) -> Analysis: ...
    def select(self, session_id: str, analysis_id: str, *, expected_revision: int) -> int: ...
    def rename(self, session_id: str, analysis_id: str, title: str) -> None: ...
    def pin(self, session_id: str, analysis_id: str) -> None: ...
    def unpin(self, session_id: str, analysis_id: str) -> None: ...
    def begin_run(self, session_id: str, run: StateTransition) -> StateTransition: ...
    def update_run(self, session_id: str, request_id: str, status: str,
                   message: str | None = None) -> StateTransition: ...
    def get_run(self, session_id: str, request_id: str) -> StateTransition: ...
    def list_runs(self, session_id: str) -> tuple[StateTransition, ...]: ...
    def fail_interrupted(self, session_id: str, message: str) -> int: ...


class SqliteExplorationRepository:
    """`ExplorationRepository` backed by a local SQLite file."""

    def __init__(self, path: str | Path):
        self._db = Database(path)

    # --- sessions ---

    def create_session(self, session_id, dataset, source_path=None, model=None):
        session = ExplorationSession(session_id=session_id, dataset=dataset)
        source = None if source_path is None else str(source_path)
        with self._db.transaction(write=True) as conn:
            try:
                conn.execute("INSERT INTO sessions (session_id, dataset, source_path) "
                             "VALUES (?, ?, ?)", (session_id, dataset.model_dump_json(), source))
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"session {session_id!r} already exists") from exc
            if model is not None:  # stored together with the session, or neither
                conn.execute("INSERT INTO relationship_models VALUES (?, ?, ?)",
                             (session_id, model.version, model.model_dump_json()))
        return session

    def get_session(self, session_id):
        with self._db.transaction() as conn:
            row = _session(conn, session_id)
            nodes = conn.execute("SELECT * FROM analyses WHERE session_id = ? ORDER BY seq",
                                 (session_id,)).fetchall()
        return ExplorationSession(
            session_id=session_id,
            dataset=DatasetState.model_validate_json(row["dataset"]),
            analyses=tuple(Analysis.model_validate_json(n["payload"]) for n in nodes),
            meta={n["analysis_id"]: AnalysisMeta(title=n["title"], saved=bool(n["saved"]))
                  for n in nodes},
            current_analysis_id=row["current_analysis_id"],
            revision=row["revision"])

    def list_sessions(self):
        """For the local application itself; do not expose to a session."""
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT session_id FROM sessions ORDER BY rowid").fetchall()
        return tuple(row[0] for row in rows)

    def check_source(self, session_id):
        with self._db.transaction() as conn:
            row = _session(conn, session_id)
        path = row["source_path"]
        if path is None or not Path(path).exists():
            raise SourceMissing(f"session {session_id!r}: source data is not available")
        expected = DatasetState.model_validate_json(row["dataset"]).source_fingerprint
        if file_fingerprint(path) != expected:
            raise SourceChanged(f"session {session_id!r}: source data has changed; "
                                "stored results do not describe it")

    # --- relationship models ---

    def add_relationship_model(self, session_id, model):
        """Append the next version; stored versions are never changed."""
        with self._db.transaction(write=True) as conn:
            _session(conn, session_id)
            latest = conn.execute("SELECT MAX(version) FROM relationship_models "
                                  "WHERE session_id = ?", (session_id,)).fetchone()[0]
            if model.version != (latest or 0) + 1:
                raise StaleRevision(f"relationship model is at version {latest or 0}")
            conn.execute("INSERT INTO relationship_models VALUES (?, ?, ?)",
                         (session_id, model.version, model.model_dump_json()))

    def get_relationship_model(self, session_id, version=None):
        """The requested or latest version; None for a single-table session."""
        with self._db.transaction() as conn:
            _session(conn, session_id)
            row = conn.execute(
                "SELECT payload FROM relationship_models WHERE session_id = ? "
                "AND version = COALESCE(?, version) ORDER BY version DESC LIMIT 1",
                (session_id, version)).fetchone()
        return None if row is None else RelationshipModel.model_validate_json(row[0])

    # --- analyses ---

    def get_analysis(self, session_id, analysis_id):
        with self._db.transaction() as conn:
            return _analysis(conn, session_id, analysis_id)

    def add_analysis(self, session_id, analysis, title, *, request_id, expected_revision):
        """Insert a root or child and complete its run, atomically.

        The new analysis is selected only if the session is still at
        `expected_revision`. A run begun with `begin_run` was accepted then, so it
        completes even if the user has selected something else since; without
        one, a stale revision is refused. A repeated `request_id` returns the
        analysis it already created.
        """
        meta = AnalysisMeta(title=title)
        with self._db.transaction(write=True) as conn:
            session = _session(conn, session_id)
            run = _find_run(conn, session_id, request_id)
            if run is not None:
                if run.parent_id != analysis.parent_id:
                    raise Conflict(f"request {request_id!r} was used with another parent")
                if run.status == "succeeded":
                    return _analysis(conn, session_id, run.analysis_id)
                if run.status not in ACTIVE:
                    raise Conflict(f"request {request_id!r} already ended as {run.status}")
            if run is None:
                _check_revision(session, expected_revision)
            _check_child(conn, session, analysis)
            try:
                conn.execute(
                    "INSERT INTO analyses (session_id, analysis_id, parent_id, payload, title) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (session_id, analysis.analysis_id, analysis.parent_id,
                     analysis.model_dump_json(), meta.title))
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"analysis {analysis.analysis_id!r} already exists") from exc
            run = run or StateTransition(
                transition_id=uuid.uuid4().hex, request_id=request_id, session_id=session_id,
                parent_id=analysis.parent_id, expected_revision=expected_revision)
            _save_run(conn, _advance(run, status="succeeded",
                                     analysis_id=analysis.analysis_id))
            if session["revision"] == expected_revision:
                _set_current(conn, session_id, analysis.analysis_id)
            else:  # the user moved on; leave their selection alone
                _set_current(conn, session_id, session["current_analysis_id"])
        return analysis

    def select(self, session_id, analysis_id, *, expected_revision):
        with self._db.transaction(write=True) as conn:
            _check_revision(_session(conn, session_id), expected_revision)
            _analysis(conn, session_id, analysis_id)
            _set_current(conn, session_id, analysis_id)
        return expected_revision + 1

    # --- presentation metadata ---

    def rename(self, session_id, analysis_id, title):
        title = AnalysisMeta(title=title).title
        self._set_meta(session_id, analysis_id, "title", title)

    def pin(self, session_id, analysis_id):
        self._set_meta(session_id, analysis_id, "saved", 1)

    def unpin(self, session_id, analysis_id):
        self._set_meta(session_id, analysis_id, "saved", 0)

    def _set_meta(self, session_id, analysis_id, column, value):
        with self._db.transaction(write=True) as conn:
            changed = conn.execute(
                f"UPDATE analyses SET {column} = ? WHERE session_id = ? AND analysis_id = ?",
                (value, session_id, analysis_id)).rowcount
        if not changed:
            raise NotFound(f"no analysis {analysis_id!r} in session {session_id!r}")

    # --- runs ---

    def begin_run(self, session_id, run):
        """Record a new run, or return the existing one for a retried request."""
        if run.session_id != session_id or run.status not in ACTIVE:
            raise Conflict("a new run must be pending or running and belong to its session")
        with self._db.transaction(write=True) as conn:
            session = _session(conn, session_id)
            existing = _find_run(conn, session_id, run.request_id)
            if existing is not None:
                return existing
            _check_revision(session, run.expected_revision)
            if run.parent_id is not None:
                _check_parent(conn, session_id, run.parent_id)
            _save_run(conn, run)
        return run

    def update_run(self, session_id, request_id, status, message=None):
        """Move an active run on; only `add_analysis` can mark it succeeded."""
        if status == "succeeded":
            raise Conflict("a run succeeds only by adding its analysis")
        with self._db.transaction(write=True) as conn:
            run = _run(conn, session_id, request_id)
            if run.status not in ACTIVE:
                raise Conflict(f"request {request_id!r} already ended as {run.status}")
            run = _advance(run, status=status, message=message)
            _save_run(conn, run)
        return run

    def get_run(self, session_id, request_id):
        with self._db.transaction() as conn:
            return _run(conn, session_id, request_id)

    def list_runs(self, session_id):
        with self._db.transaction() as conn:
            _session(conn, session_id)
            rows = conn.execute("SELECT payload FROM runs WHERE session_id = ? ORDER BY rowid",
                                (session_id,)).fetchall()
        return tuple(StateTransition.model_validate_json(row[0]) for row in rows)

    def fail_interrupted(self, session_id, message):
        """After a restart, fail runs that can no longer finish; return how many."""
        with self._db.transaction(write=True) as conn:
            _session(conn, session_id)
            rows = conn.execute(
                "SELECT payload FROM runs WHERE session_id = ? AND status IN (?, ?)",
                (session_id, *ACTIVE)).fetchall()
            for row in rows:
                run = StateTransition.model_validate_json(row[0])
                _save_run(conn, _advance(run, status="failed", message=message))
        return len(rows)


# --- helpers that run inside a transaction ---

def _session(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    if row is None:
        raise NotFound(f"no session {session_id!r}")
    return row


def _analysis(conn, session_id: str, analysis_id: str) -> Analysis:
    row = conn.execute("SELECT payload FROM analyses WHERE session_id = ? AND analysis_id = ?",
                       (session_id, analysis_id)).fetchone()
    if row is None:
        raise NotFound(f"no analysis {analysis_id!r} in session {session_id!r}")
    return Analysis.model_validate_json(row[0])


def _check_revision(session: sqlite3.Row, expected: int) -> None:
    if session["revision"] != expected:
        raise StaleRevision(f"session {session['session_id']!r} is at revision "
                            f"{session['revision']}, not {expected}")


def _check_parent(conn, session_id: str, parent_id: str) -> None:
    try:
        _analysis(conn, session_id, parent_id)
    except NotFound as exc:
        raise InvalidParent(str(exc)) from exc


def _check_child(conn, session: sqlite3.Row, analysis: Analysis) -> None:
    """Validate only the new node; stored nodes were checked when written."""
    session_id = session["session_id"]
    dataset = DatasetState.model_validate_json(session["dataset"])
    if analysis.session_id != session_id:
        raise Conflict(f"analysis belongs to session {analysis.session_id!r}")
    if ((analysis.dataset_id, analysis.dataset_version) != (dataset.dataset_id, dataset.version)
            or analysis.result.source_fingerprint != dataset.source_fingerprint):
        raise Conflict("analysis was computed from another dataset version or source")
    try:
        analysis.check(dataset)
    except ValueError as exc:
        raise Conflict(str(exc)) from exc
    if analysis.parent_id is not None:
        _check_parent(conn, session_id, analysis.parent_id)


def _set_current(conn, session_id: str, analysis_id: str) -> None:
    conn.execute("UPDATE sessions SET current_analysis_id = ?, revision = revision + 1 "
                 "WHERE session_id = ?", (analysis_id, session_id))


def _find_run(conn, session_id: str, request_id: str) -> StateTransition | None:
    row = conn.execute("SELECT payload FROM runs WHERE session_id = ? AND request_id = ?",
                       (session_id, request_id)).fetchone()
    return None if row is None else StateTransition.model_validate_json(row[0])


def _run(conn, session_id: str, request_id: str) -> StateTransition:
    run = _find_run(conn, session_id, request_id)
    if run is None:
        raise NotFound(f"no request {request_id!r} in session {session_id!r}")
    return run


def _advance(run: StateTransition, **changes) -> StateTransition:
    return StateTransition.model_validate({**dict(run), **changes})


def _save_run(conn, run: StateTransition) -> None:
    conn.execute(
        "INSERT INTO runs (session_id, request_id, status, payload) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (session_id, request_id) DO UPDATE SET "
        "status = excluded.status, payload = excluded.payload",
        (run.session_id, run.request_id, run.status, run.model_dump_json()))
