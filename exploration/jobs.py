"""Background jobs with stable status shapes, idempotent per session and request id."""
from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from exploration.contracts import JobError, JobStatus
from exploration.errors import Conflict, ExplorationError, NotFound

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
        try:
            self._update(key, status="succeeded", result=work())
        except NotAvailable as exc:
            self._fail(key, "not_available", str(exc))
        except (ExplorationError, ValueError) as exc:
            self._fail(key, "operation_failed", str(exc))
        except Exception:  # never leak internals
            log.exception("job failed, correlation id %s", self.get(*key).correlation_id)
            self._fail(key, "operation_failed", "The operation failed.")

    def _fail(self, key, code: str, message: str) -> None:
        self._update(key, status="failed", error=JobError(code=code, message=message))

    def _update(self, key, **changes) -> None:
        with self._lock:
            payload, status = self._jobs[key]
            self._jobs[key] = (payload, status.model_copy(update=changes))
