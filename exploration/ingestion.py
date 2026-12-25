"""Session-scoped CSV ingestion.

Each session directory retains the uploaded file (`source.csv`), a manifest
and a derived SQLite database. Source and referenced results live as long as
the session history. `cleanup` removes only what can be rebuilt or is not
referenced by any analysis.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd
from pydantic import BaseModel

from agent.models import ColumnProfile, DataProfile
from agent.profiler import _profile_column
from exploration.csv_reader import convert_column, read_csv
from exploration.datasource import TABLE, DataSource, build_database
from exploration.errors import (Conflict, IngestionError, NotFound, SourceChanged,
                                SourceMissing)
from exploration.fingerprint import file_fingerprint
from exploration.models import ColumnSchema, DatasetState, TableSchema
from exploration.paths import session_dir
from exploration.relationships import RelationshipModel, detect, fact_table
from exploration.repository import ExplorationRepository
from exploration.results import ResultStore
from exploration.settings import Limits

SOURCE, DATABASE, MANIFEST = "source.csv", "data.sqlite", "manifest.json"
SOURCES = "sources"  # one retained CSV per table of a multi-table dataset
Files = list[tuple[str, bytes]]


class Manifest(BaseModel):
    original_name: str
    dataset: DatasetState
    profile: DataProfile
    table_fingerprints: dict[str, str] = {}


@dataclass(frozen=True)
class LoadedDataset:
    dataset: DatasetState
    profile: DataProfile
    original_name: str
    source_path: Path
    data: DataSource


class IngestionService:
    def __init__(self, root: str | Path, repository: ExplorationRepository,
                 results: ResultStore, limits: Limits = Limits()):
        self._root = Path(root)
        self._repository = repository
        self._results = results
        self._limits = limits
        self._loaded: dict[str, LoadedDataset] = {}
        self._lock = threading.Lock()

    def ingest(self, session_id: str, filename: str, content: bytes,
               more: Files = ()) -> LoadedDataset:
        """Validate the upload and create its session; on failure nothing remains."""
        files = [(filename, content), *more]
        for name, data in files:
            self._check_upload(name, data)
        if sum(len(data) for _, data in files) > self._limits.max_bytes:
            raise IngestionError(f"files are larger than {self._limits.max_bytes} bytes")
        final = session_dir(self._root, session_id)
        with self._lock:
            if session_id in self._repository.list_sessions():
                raise Conflict(f"session {session_id!r} already has a dataset; "
                               "start a new session")
            shutil.rmtree(final, ignore_errors=True)  # left by an interrupted upload
            final.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=final.parent))
            try:
                manifest, model = (self._stage_many(staging, files) if more
                                   else (self._stage(staging, filename, content), None))
                os.replace(staging, final)
                self._repository.create_session(
                    session_id, manifest.dataset, final / (SOURCES if more else SOURCE),
                    model)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                shutil.rmtree(final, ignore_errors=True)
                raise
            return self._remember(session_id, manifest)

    def load(self, session_id: str) -> LoadedDataset:
        """Return the dataset, checking the retained source once per process."""
        with self._lock:
            if session_id in self._loaded:
                return self._loaded[session_id]
            folder = session_dir(self._root, session_id)
            session = self._repository.get_session(session_id)
            if not (folder / MANIFEST).is_file():
                raise SourceMissing(f"session {session_id!r}: retained data is not available")
            manifest = Manifest.model_validate_json((folder / MANIFEST).read_text("utf-8"))
            self._repository.check_source(session_id)
            if manifest.dataset != session.dataset:
                raise SourceChanged(f"session {session_id!r}: manifest does not match history")
            if not (folder / DATABASE).is_file():
                partial = folder / f"{DATABASE}.partial"
                partial.unlink(missing_ok=True)
                for table in manifest.dataset.tables:
                    source = (folder / SOURCES / f"{table.name}.csv"
                              if manifest.table_fingerprints else folder / SOURCE)
                    _, _, types, columns = self._parse(source)
                    build_database(partial, [c.name for c in table.columns], types, columns,
                                   table.name)
                os.replace(partial, folder / DATABASE)
            return self._remember(session_id, manifest)

    def cleanup(self, session_id: str) -> None:
        """Drop the derived database and unreferenced results. Run when idle."""
        session = self._repository.get_session(session_id)
        with self._lock:
            self._loaded.pop(session_id, None)
            (session_dir(self._root, session_id) / DATABASE).unlink(missing_ok=True)
        self._results.prune(session_id, {a.result.result_id for a in session.analyses})

    def _check_upload(self, filename: str, content: bytes) -> None:
        if (not filename or len(filename) > 200 or any(c in filename for c in "/\\:")
                or not filename.isprintable()):
            raise IngestionError("unsafe file name: use a plain name such as sales.csv")
        if not filename.lower().endswith(".csv"):
            raise IngestionError(f"unsupported file {filename!r}: upload a .csv file")
        if len(content) > self._limits.max_bytes:
            raise IngestionError(f"file is larger than {self._limits.max_bytes} bytes")

    def _parse(self, path: Path):
        names, rows = read_csv(path, self._limits)
        texts = [list(column) for column in zip(*rows)] or [[] for _ in names]
        converted = [convert_column(column) for column in texts]
        return names, len(rows), [t for t, _ in converted], [v for _, v in converted]

    def _stage(self, folder: Path, filename: str, content: bytes) -> Manifest:
        source = folder / SOURCE
        source.write_bytes(content)
        names, row_count, types, columns = self._parse(source)
        build_database(folder / DATABASE, names, types, columns)
        dataset = DatasetState(
            dataset_id=uuid.uuid4().hex, source_fingerprint=file_fingerprint(source),
            tables=(_schema(TABLE, names, types),))
        manifest = Manifest(original_name=filename, dataset=dataset,
                            profile=_data_profile(names, row_count, types, columns))
        (folder / MANIFEST).write_text(manifest.model_dump_json(), "utf-8")
        return manifest

    def _stage_many(self, folder: Path, files: Files) -> tuple[Manifest, RelationshipModel]:
        (folder / SOURCES).mkdir()
        parsed: dict = {}
        for filename, content in files:
            table = _table_name(filename)
            if table in parsed:
                raise IngestionError(f"two files give the table name {table!r}")
            source = folder / SOURCES / f"{table}.csv"
            source.write_bytes(content)
            names, row_count, types, columns = self._parse(source)
            build_database(folder / DATABASE, names, types, columns, table)
            parsed[table] = (filename, names, row_count, types, columns)
        model = detect({t: {n: (k, v) for n, k, v in zip(p[1], p[3], p[4])}
                        for t, p in parsed.items()})
        fact = fact_table(model, {t: p[2] for t, p in parsed.items()})
        order = [fact, *(t for t in parsed if t != fact)]  # analyses read tables[0] only
        dataset = DatasetState(
            dataset_id=uuid.uuid4().hex,
            source_fingerprint=file_fingerprint(folder / SOURCES),
            relationship_model_version=model.version,
            tables=tuple(_schema(t, parsed[t][1], parsed[t][3]) for t in order))
        filename, names, row_count, types, columns = parsed[fact]
        manifest = Manifest(
            original_name=filename, dataset=dataset,
            profile=_data_profile(names, row_count, types, columns),
            table_fingerprints={t: file_fingerprint(folder / SOURCES / f"{t}.csv")
                                for t in order})
        (folder / MANIFEST).write_text(manifest.model_dump_json(), "utf-8")
        return manifest, model

    def _remember(self, session_id: str, manifest: Manifest) -> LoadedDataset:
        folder = session_dir(self._root, session_id)
        loaded = LoadedDataset(
            manifest.dataset, manifest.profile, manifest.original_name,
            folder / (SOURCES if manifest.table_fingerprints else SOURCE),
            DataSource(folder / DATABASE, self._limits.max_page_rows,
                       table=manifest.dataset.tables[0].name,
                       timeout_seconds=self._limits.query_timeout_seconds,
                       max_rows=self._limits.max_result_rows,
                       max_bytes=self._limits.max_result_bytes))
        self._loaded[session_id] = loaded
        return loaded


def _table_name(filename: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", filename[:-4].lower()).strip("_")
    if not name or name.startswith("sqlite_"):
        raise IngestionError(f"cannot make a table name from {filename!r}")
    if len(name) > 60:  # keeps paths and export file names short and distinct
        name = f"{name[:51]}_{hashlib.sha256(name.encode()).hexdigest()[:8]}"
    return name


def _schema(table: str, names: list[str], types: list[str]) -> TableSchema:
    return TableSchema(name=table, columns=tuple(
        ColumnSchema(name=n, type=t) for n, t in zip(names, types)))


def _data_profile(names, row_count, types, columns) -> DataProfile:
    return DataProfile(
        source_path=SOURCE, row_count=row_count, column_count=len(names),
        is_single_row=row_count == 1,
        columns={n: _profile(t, v) for n, t, v in zip(names, types, columns)})


def _profile(kind: str, values: list) -> ColumnProfile:
    """Reuse the v1 column statistics, with the type decided at ingestion."""
    present = [v for v in values if v is not None]
    stats = _profile_column(pd.Series(present, dtype=None if present else "object"))
    changes = {"inferred_dtype": kind, "null_count": len(values) - len(present),
               "null_rate": round(1 - len(present) / len(values), 6) if values else 0.0,
               "is_all_null": not present}
    if kind == "datetime":
        changes["min_value"] = min(present, key=datetime.fromisoformat)
        changes["max_value"] = max(present, key=datetime.fromisoformat)
    return stats.model_copy(update=changes)
