"""Configurable limits for uploads and results."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 100 * 1024 * 1024
    max_rows: int = 1_000_000
    max_columns: int = 200
    preview_rows: int = 20
    max_page_rows: int = 1_000
    query_timeout_seconds: float = 10.0
    max_result_rows: int = 100_000
    max_result_bytes: int = 50_000_000
