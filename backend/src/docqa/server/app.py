"""The HTTP layer: routes, limits and error mapping over library, answering and quota.

Handlers are sync and run in the threadpool (ADR-0011). Middleware order, from
the outside in: CORS, then RequestContext (request ID, body limit, 500s, access
log), then FastAPI's exception handlers (errors.py), then the routes.
"""

import hmac
import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Header, Path, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

from docqa.answering import Answerer
from docqa.domain import Answer, AskRequest, DocumentId, DocumentInfo, Upload, WorkspaceId
from docqa.library import Library
from docqa.quota import Quota
from docqa.server.context import REQUEST_ID_HEADER, RequestContext, current_request_id
from docqa.server.errors import ApiError, ErrorSpec, install_error_handlers
from docqa.server.limits import RateLimiter, client_ip

MAX_QUESTION_CHARS = 1_000
MAX_NAME_CHARS = 255
MAX_JSON_BYTES = 64 * 1024
MULTIPART_OVERHEAD_BYTES = 64 * 1024  # boundaries and part headers around the file
_UPLOAD_PATH = re.compile(r"^/v1/workspaces/[^/]+/documents/?$")


@dataclass(frozen=True)
class Services:
    """Everything the HTTP layer needs, built by wiring.build_services."""

    version: str
    library: Library
    answerer: Answerer
    quota: Quota
    sample_workspace: WorkspaceId | None = None
    admin_key: SecretStr | None = None  # an empty key counts as unset
    cors_origins: Sequence[str] = ()
    upstream_errors: Sequence[type[Exception]] = ()  # vendor errors -> 502, picked by wiring
    asks_per_minute: int = 20
    uploads_per_hour: int = 10


class Health(BaseModel):
    status: Literal["ok"]
    version: str


class DocumentList(BaseModel):
    documents: list[DocumentInfo]


DOCUMENT_ID_PATTERN = r"^[0-9a-f]{16}$"
type _DocumentIdField = Annotated[str, StringConstraints(pattern=DOCUMENT_ID_PATTERN)]


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUESTION_CHARS)]
    thread_id: uuid.UUID | None = None
    document_ids: Annotated[list[_DocumentIdField], Field(min_length=1, max_length=20)] | None = (
        None
    )

    @field_validator("question")
    @classmethod
    def _not_blank(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("the question is blank")
        return question


def workspace_id(ws: str) -> WorkspaceId:
    """Path parameter `ws`: a UUID4, in canonical lowercase form, so one
    workspace has exactly one spelling (document IDs hash it)."""
    try:
        parsed = uuid.UUID(ws)
    except ValueError:
        parsed = None
    if parsed is None or parsed.version != 4:
        raise ApiError(ErrorSpec(422, "invalid_workspace", "The workspace ID must be a UUID4."))
    return WorkspaceId(str(parsed))


type Workspace = Annotated[WorkspaceId, Depends(workspace_id)]


def _file_name(name: str | None) -> str:
    """Names become part of an S3 key and are shown back to users: no paths,
    no control characters, nothing empty or overlong."""
    if (
        not name
        or not name.strip()
        or len(name) > MAX_NAME_CHARS
        or "/" in name
        or "\\" in name
        or name in {".", ".."}
        or any(unicodedata.category(ch).startswith("C") for ch in name)
    ):
        raise ApiError(
            ErrorSpec(400, "invalid_file_name", "The file name is empty, too long or a path.")
        )
    return name


def _rate_limited(retry_after: int) -> ApiError:
    return ApiError(
        ErrorSpec(
            429, "rate_limited", "Too many requests; slow down.", {"Retry-After": str(retry_after)}
        )
    )


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="DocQA v2", version=services.version)
    asks = RateLimiter(services.asks_per_minute, 60)
    uploads = RateLimiter(services.uploads_per_hour, 3600)

    def body_limit(method: str, path: str) -> int:
        if method == "POST" and _UPLOAD_PATH.match(path):
            return services.library.max_bytes + MULTIPART_OVERHEAD_BYTES
        return MAX_JSON_BYTES

    install_error_handlers(app, services.upstream_errors)
    app.add_middleware(RequestContext, body_limit=body_limit)
    app.add_middleware(
        CORSMiddleware,  # added last, so outermost: error responses carry CORS headers too
        allow_origins=list(services.cors_origins),
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
    )

    def is_admin(key: str | None) -> bool:
        expected = services.admin_key.get_secret_value() if services.admin_key else ""
        if not expected or not key:  # an empty key must never match an empty setting
            return False
        return hmac.compare_digest(key.encode(), expected.encode())

    def guard_sample_workspace(ws: WorkspaceId, admin_key: str | None) -> None:
        if ws == services.sample_workspace and not is_admin(admin_key):
            raise ApiError(
                ErrorSpec(403, "sample_workspace_read_only", "The sample workspace is read-only.")
            )

    @app.get("/health")
    def health() -> Health:  # pyright: ignore[reportUnusedFunction]  # registered by the decorator
        return Health(status="ok", version=services.version)

    @app.post("/v1/workspaces/{ws}/documents", status_code=201)
    def add_document(  # pyright: ignore[reportUnusedFunction]  # registered by the decorator
        ws: Workspace,
        request: Request,
        file: Annotated[UploadFile, File()],
        x_admin_key: Annotated[str | None, Header()] = None,
    ) -> DocumentInfo:
        guard_sample_workspace(ws, x_admin_key)
        if not is_admin(x_admin_key) and (retry := uploads.hit(client_ip(request))) is not None:
            raise _rate_limited(retry)
        name = _file_name(file.filename)
        upload = Upload(
            name=name,
            content_type=file.content_type or "application/octet-stream",
            data=file.file.read(),
        )
        return services.library.add(ws, upload)

    @app.get("/v1/workspaces/{ws}/documents")
    def list_documents(ws: Workspace) -> DocumentList:  # pyright: ignore[reportUnusedFunction]  # registered by the decorator
        return DocumentList(documents=services.library.list(ws))

    @app.delete("/v1/workspaces/{ws}/documents/{document_id}", status_code=204)
    def remove_document(  # pyright: ignore[reportUnusedFunction]  # registered by the decorator
        ws: Workspace,
        document_id: Annotated[str, Path(pattern=DOCUMENT_ID_PATTERN)],
        x_admin_key: Annotated[str | None, Header()] = None,
    ) -> Response:
        guard_sample_workspace(ws, x_admin_key)
        services.library.remove(ws, DocumentId(document_id))
        return Response(status_code=204)

    @app.post("/v1/workspaces/{ws}/ask")
    def ask(ws: Workspace, body: AskBody, request: Request) -> Answer:  # pyright: ignore[reportUnusedFunction]  # registered by the decorator
        if (retry := asks.hit(client_ip(request))) is not None:
            raise _rate_limited(retry)
        if not services.quota.take(datetime.now(UTC).date()):
            raise ApiError(
                ErrorSpec(
                    429,
                    "daily_limit_reached",
                    "The demo's daily question limit is reached; try again tomorrow (UTC).",
                )
            )
        ask_request = AskRequest(
            workspace=ws,
            question=body.question,
            thread_id=str(body.thread_id) if body.thread_id else None,
            document_ids=[DocumentId(d) for d in body.document_ids] if body.document_ids else None,
        )
        metadata = {"request_id": current_request_id() or "", "version": services.version}
        return services.answerer.ask(ask_request, metadata=metadata)

    return app
