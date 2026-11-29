"""Per-request context: request IDs, the body-size limit, 500s and the access log.

RequestContext is a plain ASGI middleware so it can (1) refuse an oversize
body by Content-Length before anything reads it, (2) stop counting bytes the
moment a body without a trustworthy length passes the limit, and (3) answer
any unhandled exception with a 500 that carries only a code and a request ID.
"""

import logging
import time
import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

log = logging.getLogger("docqa.request")

REQUEST_ID_HEADER = "X-Request-ID"

type BodyLimit = Callable[[str, str], int]
"""(method, path) -> the most body bytes that request may send."""


def current_request_id() -> str | None:
    return _request_id.get()


def error_json(
    status: int,
    code: str,
    message: str,
    request_id: str | None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """The one place the error envelope is built."""
    body = {"error": {"code": code, "message": message, "request_id": request_id}}
    return JSONResponse(body, status_code=status, headers=dict(headers or {}))


_TOO_LARGE = (413, "payload_too_large", "The request body is over the size limit.")


class RequestContext:
    def __init__(self, app: ASGIApp, *, body_limit: BodyLimit) -> None:
        self._app = app
        self._body_limit = body_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        _request_id.set(request_id)
        started_at = time.perf_counter()
        method: str = scope["method"]
        path: str = scope["path"]
        limit = self._body_limit(method, path)
        status = 500
        response_started = False
        too_large = False
        received = 0

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True  # the app sees a disconnect and stops reading
                    return {"type": "http.disconnect"}
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal status, response_started
            if too_large and not response_started:
                return  # drop whatever the app says about the cut-off body; 413 follows
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        async def reply(response_status: int, code: str, message: str) -> None:
            nonlocal status
            status = response_status
            headers = {REQUEST_ID_HEADER: request_id}
            response = error_json(response_status, code, message, request_id, headers)
            await response(scope, receive, send)

        try:
            declared = Headers(scope=scope).get("content-length")
            if declared is not None and (not declared.isdigit() or int(declared) > limit):
                await reply(*_TOO_LARGE)
                return
            try:
                await self._app(scope, limited_receive, tracked_send)
            except Exception:
                if too_large:
                    pass  # the app failed on the cut-off body; that is the 413 below
                elif response_started:
                    log.exception("unhandled error after the response started")
                    raise
                else:
                    log.exception("unhandled error")
                    await reply(500, "internal_error", "Internal error.")
                    return
            if too_large and not response_started:
                await reply(*_TOO_LARGE)
        finally:
            log.info(
                "request",
                extra={
                    "method": method,
                    "path": path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 1),
                },
            )
