"""FastAPI adapter: routing and error mapping only."""
from __future__ import annotations

import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from exploration.contracts import (ExportRequest, RelationshipDecision, RenameRequest,
                                   SelectRequest, TransitionRequest)
from exploration.errors import (Conflict, ExplorationError, IngestionError, InvalidParent,
                                NotFound, SourceChanged, SourceMissing, VisualizationError)
from exploration.service import ExplorationService

STATIC = Path(__file__).with_name("static")
JSON_LIMIT = 64 * 1024
log = logging.getLogger(__name__)


def create_app(service: ExplorationService) -> FastAPI:
    app = FastAPI(title="Exploration", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin.split("//")[-1] != request.headers.get("host"):
                return _error(400, "invalid_request", "cross-origin request refused")
            cap = JSON_LIMIT
            if request.url.path == "/api/sessions":
                cap += service.limits.max_bytes
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > cap:
                return _error(400, "payload_too_large", "request body is missing or too large")
        try:
            return await call_next(request)
        except Exception:
            correlation = uuid.uuid4().hex
            log.exception("request failed, correlation id %s", correlation)
            return _error(500, "operation_failed", "The operation failed.", correlation)

    app.add_middleware(TrustedHostMiddleware,
                       allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    def handles(status: int, code: str):
        def handler(request: Request, exc: Exception):
            return _error(status, code, str(exc))
        return handler

    for kind in (ValueError, IngestionError, VisualizationError):
        app.add_exception_handler(kind, handles(400, "invalid_request"))
    for kind in (Conflict, InvalidParent, SourceChanged, SourceMissing):
        app.add_exception_handler(kind, handles(409, "conflict"))
    app.add_exception_handler(NotFound, handles(404, "not_found"))
    app.add_exception_handler(ExplorationError, lambda r, e: _error(
        500, "operation_failed", "The operation failed."))
    app.add_exception_handler(RequestValidationError, lambda r, e: _error(
        400, "invalid_request", "; ".join(str(x["msg"]) for x in e.errors())))
    app.add_exception_handler(HTTPException, lambda r, e: _error(
        e.status_code, "not_found" if e.status_code == 404 else "invalid_request",
        str(e.detail)))

    base = "/api/sessions/{session_id}"
    node = base + "/analyses/{analysis_id}"

    @app.post("/api/sessions", status_code=202)
    def upload(file: list[UploadFile]):
        first, *more = [(f.filename or "", f.file.read(service.limits.max_bytes + 1))
                        for f in file]
        return service.upload(*first, more)

    @app.get(base + "/relationships")
    def relationships(session_id: str):
        return {"model": service.relationships(session_id)}

    @app.post(base + "/relationships")
    def decide(session_id: str, body: RelationshipDecision):
        return {"model": service.decide_relationship(
            session_id, body.relationship_id, body.status, body.expected_version)}

    @app.get(base)
    def session(session_id: str):
        return service.session(session_id)

    @app.get(base + "/initial")
    def initial(session_id: str):
        return service.initial_analyses(session_id)

    @app.get(node)
    def analysis(session_id: str, analysis_id: str, offset: int = Query(0, ge=0),
                 limit: int = Query(500, ge=0, le=1000)):
        return service.analysis(session_id, analysis_id, offset, limit)

    @app.post(base + "/select")
    def select(session_id: str, body: SelectRequest):
        return service.select(session_id, body.analysis_id, body.expected_revision)

    @app.post(node + "/rename")
    def rename(session_id: str, analysis_id: str, body: RenameRequest):
        return service.rename(session_id, analysis_id, body.title)

    @app.post(node + "/pin")
    def pin(session_id: str, analysis_id: str):
        return service.set_saved(session_id, analysis_id, True)

    @app.post(node + "/unpin")
    def unpin(session_id: str, analysis_id: str):
        return service.set_saved(session_id, analysis_id, False)

    @app.post(base + "/transitions", status_code=202)
    def transition(session_id: str, body: TransitionRequest):
        _same(session_id, body.session_id)
        return service.transition(body)

    @app.post(base + "/exports", status_code=202)
    def export(session_id: str, body: ExportRequest):
        _same(session_id, body.session_id)
        return service.export(body)

    @app.get(base + "/exports/download")
    def download(session_id: str):
        return FileResponse(service.download(session_id), media_type="application/zip",
                            filename="powerbi-project.zip")

    @app.get(base + "/exports/specs/{spec_id}")
    def export_spec(session_id: str, spec_id: str):
        return service.export_spec(session_id, spec_id)

    @app.get(base + "/jobs/{request_id}")
    def job(session_id: str, request_id: str):
        return service.job(session_id, request_id)

    if STATIC.is_dir():
        app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app


def _same(path_id: str, body_id: str) -> None:
    if path_id != body_id:
        raise ValueError("session_id does not match the address")


def _error(status: int, code: str, message: str, correlation: str | None = None):
    return JSONResponse(status_code=status, content={"error": {
        "code": code, "message": message, "correlation_id": correlation or uuid.uuid4().hex}})
