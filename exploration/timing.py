"""Per-stage durations of the job running on this thread."""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

_stages: ContextVar[dict | None] = ContextVar("stages", default=None)


@contextmanager
def collect():
    """Gather the stages timed inside this block, in milliseconds."""
    found: dict[str, float] = {}
    token = _stages.set(found)
    try:
        yield found
    finally:
        _stages.reset(token)


@contextmanager
def stage(name: str):
    start = time.perf_counter()
    try:
        yield
    finally:
        found = _stages.get()
        if found is not None:
            found[name] = round((time.perf_counter() - start) * 1000, 2)
