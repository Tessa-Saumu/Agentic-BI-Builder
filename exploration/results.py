"""Durable, complete query results.

Each result is one JSON-lines file of ordered rows. Reads verify its checksum
and that it was computed from the caller's dataset and source. The bounded
`preview` is only for prompts; analysis uses `rows`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import uuid
from pathlib import Path
from typing import Iterable, Sequence

from exploration.errors import NotFound, ResultCorrupt, SourceChanged
from exploration.models import DatasetState, ResultColumn, ResultReference
from exploration.paths import session_dir
from exploration.settings import Limits

_PYTHON = {"integer": (int,), "float": (int, float), "string": (str,),
           "boolean": (bool, int), "datetime": (str,)}
Row = tuple


class ResultStore:
    def __init__(self, root: str | Path, limits: Limits = Limits()):
        self._root = Path(root)
        self._limits = limits

    def save(self, session_id: str, dataset: DatasetState, sql: str, params: Sequence,
             columns: Sequence[ResultColumn], rows: Iterable[Sequence]) -> ResultReference:
        """Store every row in order and return its reference."""
        lines = [_encode(row, columns) for row in rows]
        content = "".join(lines).encode("utf-8")
        reference = ResultReference(
            result_id=uuid.uuid4().hex, dataset_id=dataset.dataset_id,
            dataset_version=dataset.version, source_fingerprint=dataset.source_fingerprint,
            query_hash=query_hash(sql, params), checksum=hashlib.sha256(content).hexdigest(),
            row_count=len(lines), columns=tuple(columns))
        path = self._path(session_id, reference.result_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        try:
            partial.write_bytes(content)
            os.replace(partial, path)
        finally:
            partial.unlink(missing_ok=True)
        return reference

    def rows(self, session_id: str, reference: ResultReference,
             dataset: DatasetState) -> tuple[Row, ...]:
        """The complete ordered result, for calculations and export."""
        if ((reference.dataset_id, reference.dataset_version, reference.source_fingerprint)
                != (dataset.dataset_id, dataset.version, dataset.source_fingerprint)):
            raise SourceChanged("result was computed from another dataset or source")
        try:
            content = self._path(session_id, reference.result_id).read_bytes()
        except FileNotFoundError as exc:
            raise NotFound(f"no result {reference.result_id!r} in session "
                           f"{session_id!r}") from exc
        if hashlib.sha256(content).hexdigest() != reference.checksum:
            raise ResultCorrupt(f"result {reference.result_id!r} failed its checksum")
        rows = tuple(tuple(json.loads(line)) for line in content.decode("utf-8").split("\n")
                     if line)
        if len(rows) != reference.row_count:
            raise ResultCorrupt(f"result {reference.result_id!r} has the wrong row count")
        return rows

    def page(self, session_id, reference, dataset, offset: int, limit: int) -> tuple[Row, ...]:
        if offset < 0 or limit < 0:
            raise ValueError("offset and limit must not be negative")
        limit = min(limit, self._limits.max_page_rows)
        return self.rows(session_id, reference, dataset)[offset:offset + limit]

    def preview(self, session_id, reference, dataset) -> tuple[Row, ...]:
        """A bounded sample for prompts, never for calculations."""
        return self.page(session_id, reference, dataset, 0, self._limits.preview_rows)

    def delete(self, session_id: str, reference: ResultReference) -> None:
        """Remove one staged result that no analysis references."""
        self._path(session_id, reference.result_id).unlink(missing_ok=True)

    def prune(self, session_id: str, keep: set[str]) -> None:
        """Delete results whose ids are not in `keep`."""
        for path in (session_dir(self._root, session_id) / "results").glob("*"):
            if path.stem not in keep:
                path.unlink()

    def _path(self, session_id: str, result_id: str) -> Path:
        if not result_id.isalnum():
            raise NotFound(f"invalid result id {result_id!r}")
        return session_dir(self._root, session_id) / "results" / f"{result_id}.jsonl"


def query_hash(sql: str, params: Sequence) -> str:
    return hashlib.sha256(json.dumps([sql, list(params)]).encode("utf-8")).hexdigest()


def _encode(row: Sequence, columns: Sequence[ResultColumn]) -> str:
    if len(row) != len(columns):
        raise ValueError("row width does not match the result columns")
    values = []
    for value, column in zip(row, columns):
        if value is not None:
            if type(value) not in _PYTHON[column.type] or (
                    isinstance(value, float) and not math.isfinite(value)):
                raise ValueError(f"column {column.name!r}: {value!r} is not {column.type}")
            if column.type == "boolean":
                value = bool(value)
        values.append(value)
    return json.dumps(values) + "\n"
