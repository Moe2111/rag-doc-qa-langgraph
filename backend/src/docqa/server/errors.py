"""The error envelope and the exception -> HTTP mapping (ADR-0018).

Every error body is {"error": {"code", "message", "request_id"}}. Messages are
fixed strings chosen here: never exception text, never request input.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from docqa.answering import ThreadNotFound
from docqa.library import (
    DocumentNotFound,
    FileTooLarge,
    NoTextFound,
    UnsupportedFileType,
    WorkspaceFull,
)
from docqa.server.context import current_request_id, error_json

log = logging.getLogger("docqa.server")


@dataclass(frozen=True)
class ErrorSpec:
    """One error as the client sees it."""

    status: int
    code: str
    message: str
    headers: dict[str, str] = field(default_factory=dict[str, str])

    def response(self) -> JSONResponse:
        return error_json(self.status, self.code, self.message, current_request_id(), self.headers)


class ApiError(Exception):
    """Raised by routes for an error the HTTP layer itself detects."""

    def __init__(self, spec: ErrorSpec) -> None:
        super().__init__(spec.code)
        self.spec = spec


# Domain errors, raised by modules that never know about HTTP.
DOMAIN_ERRORS: dict[type[Exception], ErrorSpec] = {
    FileTooLarge: ErrorSpec(413, "file_too_large", "The file is over the size limit."),
    UnsupportedFileType: ErrorSpec(
        415, "unsupported_file_type", "Only PDF, plain text and Markdown files are supported."
    ),
    NoTextFound: ErrorSpec(422, "no_text_found", "No text could be extracted from the file."),
    WorkspaceFull: ErrorSpec(
        409, "workspace_full", "The workspace holds the maximum number of documents."
    ),
    DocumentNotFound: ErrorSpec(404, "document_not_found", "No such document in this workspace."),
    ThreadNotFound: ErrorSpec(
        404, "thread_not_found", "The conversation has expired; start a new one."
    ),
}

UPSTREAM_UNAVAILABLE = ErrorSpec(
    502, "upstream_unavailable", "A model service is unavailable; try again later."
)

# Starlette's own HTTP errors (unknown route, wrong method, unreadable body).
_HTTP_ERRORS = {
    400: ErrorSpec(400, "bad_request", "The request could not be read."),
    404: ErrorSpec(404, "not_found", "No such route."),
    405: ErrorSpec(405, "method_not_allowed", "Method not allowed on this route."),
}

# Only these names may appear in a validation message: any other loc part
# (an unknown JSON key, say) is client input.
_FIELDS = frozenset({"question", "thread_id", "document_ids", "file", "document_id"})


def _invalid_request(exc: RequestValidationError) -> ErrorSpec:
    fields = sorted({str(p) for e in exc.errors() for p in e.get("loc", ()) if p in _FIELDS})
    message = f"Invalid fields: {', '.join(fields)}." if fields else "Invalid request."
    return ErrorSpec(422, "invalid_request", message)


def install_error_handlers(app: FastAPI, upstream_errors: Sequence[type[Exception]]) -> None:
    """Map every known exception to the envelope. Anything else reaches the
    RequestContext middleware, which answers 500 internal_error."""

    def spec_for(exc: Exception) -> ErrorSpec:
        if isinstance(exc, ApiError):
            return exc.spec
        if isinstance(exc, RequestValidationError):
            return _invalid_request(exc)
        if isinstance(exc, HTTPException):
            default = ErrorSpec(exc.status_code, "http_error", "The request failed.")
            spec = _HTTP_ERRORS.get(exc.status_code, default)
            return ErrorSpec(spec.status, spec.code, spec.message, dict(exc.headers or {}))
        for kind, spec in DOMAIN_ERRORS.items():
            if isinstance(exc, kind):
                return spec
        log.warning("upstream model or embedding API failed", exc_info=exc)
        return UPSTREAM_UNAVAILABLE  # the only other kinds registered below

    async def on_error(_: Request, exc: Exception) -> JSONResponse:
        return spec_for(exc).response()

    handled = [ApiError, RequestValidationError, HTTPException, *DOMAIN_ERRORS, *upstream_errors]
    for kind in handled:
        app.add_exception_handler(kind, on_error)
