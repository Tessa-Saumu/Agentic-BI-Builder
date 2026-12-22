"""Background jobs with stable status shapes, idempotent per session and request id."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from exploration.contracts import JobError, JobStatus
from exploration.errors import Conflict, ExplorationError, NotFound
from exploration.timing import collect

log = logging.getLogger(__name__)


class NotAvailable(ExplorationError):
    """The operation has no handler yet."""


class JobRunner:
    """Jobs live in memory; persisted runs are failed at the next startup."""

    def __init__(self, workers: int = 2):
        self._pool = ThreadPoolExecutor(max_workers=workers)
        self._jobs: dict[tuple[str, str], tuple[object, JobStatus]] = {}
        self._lock = threading.Lock()

    def submit(self, session_id: str, request_id: str, payload: object,
               work: Callable[[], dict]) -> JobStatus:
        key = (session_id, request_id)
        with self._lock:
            if key in self._jobs:
                previous, status = self._jobs[key]
                if previous != payload:
                    raise Conflict(f"request {request_id!r} was used with other input")
                return status
            status = JobStatus(session_id=session_id, request_id=request_id,
                               correlation_id=uuid.uuid4().hex)
            self._jobs[key] = (payload, status)
        self._pool.submit(self._run, key, work)
        return status

    def exists(self, session_id: str, request_id: str) -> bool:
        with self._lock:
            return (session_id, request_id) in self._jobs

    def get(self, session_id: str, request_id: str) -> JobStatus:
        with self._lock:
            if (session_id, request_id) not in self._jobs:
                raise NotFound(f"no job {request_id!r} in session {session_id!r}")
            return self._jobs[session_id, request_id][1]

    def close(self) -> None:
        self._pool.shutdown(wait=True)

    def _run(self, key, work) -> None:
        self._update(key, status="running")
        start = time.perf_counter()
        with collect() as stages:
            outcome = self._outcome(key, work)
        stages["total"] = round((time.perf_counter() - start) * 1000, 2)
        status = self.get(*key)
        result = outcome.get("result") or {}
        # Identifiers and durations only: no rows, message text or secrets.
        log.info("run %s", json.dumps({
            "correlation_id": status.correlation_id, "status": outcome["status"],
            "outcome": result.get("status"), "stages_ms": stages}))
        self._update(key, timings=stages, **outcome)

    def _outcome(self, key, work) -> dict:
        try:
            return {"status": "succeeded", "result": work()}
        except NotAvailable as exc:
            return _failure("not_available", str(exc))
        except (ExplorationError, ValueError) as exc:
            return _failure("operation_failed", str(exc))
        except Exception as exc:  # never leak internals, even to the log
            log.error("job failed with %s, correlation id %s", type(exc).__name__,
                      self.get(*key).correlation_id)
            return _failure("operation_failed", "The operation failed. Try again.")

    def _update(self, key, **changes) -> None:
        with self._lock:
            payload, status = self._jobs[key]
            self._jobs[key] = (payload, status.model_copy(update=changes))


def _failure(code: str, message: str) -> dict:
    return {"status": "failed", "error": JobError(code=code, message=message)}
