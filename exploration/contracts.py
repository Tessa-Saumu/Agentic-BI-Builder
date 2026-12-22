"""Typed request and response shapes of the application service."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from exploration.models import Frozen, Id

RequestId = Field(min_length=1, max_length=100)


class SelectRequest(Frozen):
    analysis_id: Id
    expected_revision: int = Field(ge=0)


class RenameRequest(Frozen):
    title: str = Field(min_length=1, max_length=200)


class RelationshipDecision(Frozen):
    relationship_id: Id
    status: Literal["confirmed", "rejected"]
    expected_version: int = Field(ge=1)


class JobRequest(Frozen):
    session_id: Id
    parent_analysis_id: Id
    request_id: str = RequestId
    expected_revision: int = Field(ge=0)


class TransitionRequest(JobRequest):
    message: str = Field(min_length=1, max_length=2000)


class ExportRequest(JobRequest):
    analysis_ids: tuple[Id, ...] = Field(min_length=1, max_length=50)
    report_title: str = Field(min_length=1, max_length=200)


class JobError(Frozen):
    code: str
    message: str


class JobStatus(Frozen):
    session_id: str
    request_id: str
    correlation_id: str
    status: Literal["pending", "running", "succeeded", "failed"] = "pending"
    result: dict[str, Any] | None = None
    error: JobError | None = None
    timings: dict[str, float] = Field(default_factory=dict)  # stage name -> ms


class Node(Frozen):
    analysis_id: str
    parent_id: str | None
    title: str
    saved: bool
    type: str


class SessionView(Frozen):
    session_id: str
    revision: int
    current_analysis_id: str | None
    analyses: tuple[Node, ...]


class AnalysisView(Frozen):
    node: Node
    spec: dict[str, Any]
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    offset: int
    total_rows: int
    details: dict[str, Any]
