"""Strict CSV reading and lossless column typing.

Only an empty field is null, so text such as "NA" or "null" survives. A column
gets a non-string type only if every non-null value converts without loss;
mixed columns stay strings. Values are never trimmed. Dates must be ISO
(YYYY-MM-DD, optionally with a time and no zone) and are stored in one form, so
that text order is time order and one moment is one value.
"""
from __future__ import annotations

import csv
import math
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from exploration.errors import IngestionError
from exploration.settings import Limits

_INTEGER = re.compile(r"-?(0|[1-9][0-9]*)")
_FLOAT = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?")
_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.(\d{3}|\d{6}))?)?)?")


def read_csv(path: Path, limits: Limits) -> tuple[list[str], list[list[str]]]:
    """Return the header (names stripped) and every data row as text."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = _header(next(reader, None), limits)
            rows = []
            for row in reader:
                if not row and len(header) > 1:
                    continue  # blank line
                row = row or [""]
                if len(row) != len(header):
                    raise IngestionError(
                        f"malformed CSV: line {reader.line_num} has {len(row)} fields, "
                        f"the header has {len(header)}")
                if any("\0" in value for value in row):
                    raise IngestionError(f"malformed CSV: NUL byte on line {reader.line_num}")
                if len(rows) >= limits.max_rows:
                    raise IngestionError(f"file has more than {limits.max_rows} rows")
                rows.append(row)
    except UnicodeDecodeError as exc:
        raise IngestionError("file is not UTF-8 text; save it as CSV UTF-8") from exc
    except csv.Error as exc:
        raise IngestionError(f"malformed CSV: {exc}") from exc
    return header, rows


def _header(row: list[str] | None, limits: Limits) -> list[str]:
    names = [re.sub(r"[\r\n\t]+", " ", name).strip() for name in row or []]
    if not names:
        raise IngestionError("file is empty; it needs a header row")
    if len(names) > limits.max_columns:
        raise IngestionError(f"file has more than {limits.max_columns} columns")
    if any(not name or "\0" in name for name in names):
        raise IngestionError("every column needs a name in the header row")
    seen: set[str] = set()
    for name in names:
        if name.lower() in seen:  # SQLite column names ignore case
            raise IngestionError(f"ambiguous column name {name!r}: rename the duplicates")
        seen.add(name.lower())
    return names


def _is_integer(text: str) -> bool:
    return (bool(_INTEGER.fullmatch(text)) and len(text) <= 20  # int() caps its input
            and -(2**63) <= int(text) < 2**63)


def _is_float(text: str) -> bool:
    if not _FLOAT.fullmatch(text):
        return False
    number = float(text)
    return math.isfinite(number) and Decimal(repr(number)) == Decimal(text)


def _is_datetime(text: str) -> bool:
    if not _DATETIME.fullmatch(text):
        return False
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def _moment(text: str) -> str:
    """'YYYY-MM-DD', with ' HH:MM:SS[.ffffff]' only when it is not midnight."""
    moment = datetime.fromisoformat(text)
    if moment == datetime.combine(moment.date(), datetime.min.time()):
        return moment.date().isoformat()
    return moment.isoformat(sep=" ")


_TYPES = (
    ("integer", _is_integer, int),
    ("float", _is_float, float),
    ("boolean", lambda t: t.lower() in ("true", "false"), lambda t: t.lower() == "true"),
    ("datetime", _is_datetime, _moment),
)


def convert_column(texts: list[str]) -> tuple[str, list]:
    """Return the column type and its values, with None for empty fields."""
    present = [text for text in texts if text != ""]
    for kind, accepts, convert in _TYPES:
        if present and all(map(accepts, present)):
            return kind, [None if text == "" else convert(text) for text in texts]
    return "string", [None if text == "" else text for text in texts]
