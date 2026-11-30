"""Server starter tests (docs/ARCHITECTURE.md): routes, error mapping, limits,
the daily cap and the sample workspace, over memory adapters. No paid APIs."""

import json
import logging
import uuid
from collections.abc import Iterator, Sequence
from typing import Any, Protocol

import pytest
from fastapi.testclient import TestClient
from langchain_core.embeddings import DeterministicFakeEmbedding
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from docqa.answering import Answerer, Grade, Models, OfflineModels
from docqa.corpus import Corpus, MemoryChunkStore
from docqa.domain import Passage, WorkspaceId
from docqa.library import Library, MemoryBlobStore
from docqa.quota import MemoryQuotaStore, Quota
from docqa.server import Services, configure_logging, create_app
from docqa.settings import Settings
from docqa.wiring import build_services, checkpoint_serde

WS = "3f0c1b9e-6a51-4d4e-9a57-0c0d8f6f2a11"
SAMPLE_WS = "9b2d7c41-1e0f-4f7a-8b3c-5d6e7f8a9b0c"
ADMIN_KEY = "admin-secret"
TEXT = b"The CSF 2.0 has six Functions: Govern, Identify, Protect, Detect, Respond, Recover."


class FailingModels(OfflineModels):
    """Every grade raises `error`, as a broken model client would."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def grade(self, question: str, passages: Sequence[Passage]) -> Grade:
        raise self._error


class _Response(Protocol):
    """What these tests read from a TestClient response (httpx or httpx2)."""

    @property
    def status_code(self) -> int: ...
    @property
    def headers(self) -> Any: ...
    @property
    def text(self) -> str: ...
    def json(self) -> Any: ...


class UpstreamDown(Exception):
    """Stands in for a vendor SDK error that wiring lists in upstream_errors."""


def _services(
    *,
    models: Models | None = None,
    max_bytes: int = 10_000_000,
    max_documents: int = 20,
    daily_cap: int = 100,
    asks_per_minute: int = 20,
    uploads_per_hour: int = 10,
    admin_key: str | None = ADMIN_KEY,
) -> Services:
    corpus = Corpus(MemoryChunkStore(), DeterministicFakeEmbedding(size=16))
    library = Library(corpus, MemoryBlobStore(), max_bytes=max_bytes, max_documents=max_documents)
    answerer = Answerer(corpus, models or OfflineModels(), InMemorySaver(serde=checkpoint_serde()))
    return Services(
        version="test",
        library=library,
        answerer=answerer,
        quota=Quota(MemoryQuotaStore(), daily_cap),
        sample_workspace=WorkspaceId(SAMPLE_WS),
        admin_key=SecretStr(admin_key) if admin_key is not None else None,
        cors_origins=["https://docqa.example"],
        upstream_errors=[UpstreamDown],
        asks_per_minute=asks_per_minute,
        uploads_per_hour=uploads_per_hour,
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(_services()), raise_server_exceptions=False) as test_client:
        yield test_client


def _client(services: Services) -> TestClient:
    return TestClient(create_app(services), raise_server_exceptions=False)


def _upload(
    client: TestClient,
    name: str = "csf.txt",
    data: bytes = TEXT,
    *,
    ws: str = WS,
    headers: dict[str, str] | None = None,
) -> "_Response":
    files = {"file": (name, data, "text/plain")}
    return client.post(f"/v1/workspaces/{ws}/documents", files=files, headers=headers)


def _ask(client: TestClient, ws: str = WS, **body: object) -> "_Response":
    return client.post(
        f"/v1/workspaces/{ws}/ask", json={"question": "What are the Functions?", **body}
    )


def _error(response: "_Response") -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# Routes


def test_an_upload_returns_its_document_info(client: TestClient) -> None:
    response = _upload(client)

    assert response.status_code == 201
    assert response.json()["name"] == "csf.txt"
    assert response.json()["chunks"] == 1


def test_list_returns_the_workspace_documents(client: TestClient) -> None:
    added = _upload(client).json()

    response = client.get(f"/v1/workspaces/{WS}/documents")

    assert response.status_code == 200
    assert response.json() == {"documents": [added]}


def test_delete_removes_the_document(client: TestClient) -> None:
    added = _upload(client).json()

    response = client.delete(f"/v1/workspaces/{WS}/documents/{added['document_id']}")

    assert response.status_code == 204
    assert client.get(f"/v1/workspaces/{WS}/documents").json() == {"documents": []}


def test_ask_returns_a_cited_answer(client: TestClient) -> None:
    _upload(client)

    response = _ask(client)

    assert response.status_code == 200
    assert response.json()["refused"] is False
    assert response.json()["citations"][0]["name"] == "csf.txt"


def test_a_follow_up_continues_the_thread(client: TestClient) -> None:
    _upload(client)
    thread_id = _ask(client).json()["thread_id"]

    response = _ask(client, thread_id=thread_id)

    assert response.status_code == 200
    assert response.json()["thread_id"] == thread_id


def test_memory_adapters_serve_the_api_end_to_end() -> None:
    services = build_services(Settings.model_validate({"docqa_adapters": "memory"}))
    with _client(services) as client:
        _upload(client)

        response = _ask(client)

    assert response.status_code == 200
    assert response.json()["citations"]


# Domain errors -> HTTP


def test_an_oversize_file_is_file_too_large() -> None:
    with _client(_services(max_bytes=10)) as client:
        assert _error(_upload(client)) == (413, "file_too_large")


def test_an_image_is_unsupported_file_type(client: TestClient) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    assert _error(_upload(client, "photo.png", png)) == (415, "unsupported_file_type")


def test_a_blank_text_file_is_no_text_found(client: TestClient) -> None:
    assert _error(_upload(client, "blank.txt", b"   \n\n  ")) == (422, "no_text_found")


def test_one_document_too_many_is_workspace_full() -> None:
    with _client(_services(max_documents=1)) as client:
        _upload(client, "one.txt")

        assert _error(_upload(client, "two.txt")) == (409, "workspace_full")


def test_deleting_an_unknown_document_is_document_not_found(client: TestClient) -> None:
    response = client.delete(f"/v1/workspaces/{WS}/documents/0123456789abcdef")

    assert _error(response) == (404, "document_not_found")


def test_an_unknown_thread_is_thread_not_found(client: TestClient) -> None:
    assert _error(_ask(client, thread_id=str(uuid.uuid4()))) == (404, "thread_not_found")


def test_an_upstream_failure_is_upstream_unavailable() -> None:
    with _client(_services(models=FailingModels(UpstreamDown("529 overloaded")))) as client:
        _upload(client)

        assert _error(_ask(client)) == (502, "upstream_unavailable")


def test_a_500_never_leaks_exception_text() -> None:
    error = RuntimeError("password=hunter2 at db.internal")
    with _client(_services(models=FailingModels(error))) as client:
        _upload(client)

        response = _ask(client)

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "Internal error.",
            "request_id": response.headers["X-Request-ID"],
        }
    }


# Validation


@pytest.mark.parametrize(
    "ws",
    [
        "not-a-uuid",
        "6ba7b810-9dad-11d1-80b4-00c04fd430c8",  # UUID1
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_a_workspace_that_is_not_a_uuid4_is_rejected(client: TestClient, ws: str) -> None:
    assert _error(client.get(f"/v1/workspaces/{ws}/documents")) == (422, "invalid_workspace")


def test_an_uppercase_workspace_id_is_the_same_workspace(client: TestClient) -> None:
    _upload(client, ws=WS.upper())

    response = client.get(f"/v1/workspaces/{WS}/documents")

    assert len(response.json()["documents"]) == 1


@pytest.mark.parametrize(
    "name",
    ["../etc.txt", "dir/file.txt", "dir\\file.txt", "..", "x" * 256 + ".txt", " "],
)
def test_an_unsafe_file_name_is_rejected(client: TestClient, name: str) -> None:
    assert _error(_upload(client, name)) == (400, "invalid_file_name")


def test_a_file_name_with_a_control_character_is_rejected(client: TestClient) -> None:
    # Built by hand: httpx percent-escapes control characters in file names.
    body = (
        b"--b\r\n"
        b'Content-Disposition: form-data; name="file"; filename="bad\x07.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n" + TEXT + b"\r\n--b--\r\n"
    )

    response = client.post(
        f"/v1/workspaces/{WS}/documents",
        content=body,
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )

    assert _error(response) == (400, "invalid_file_name")


def test_a_question_over_1000_characters_is_rejected(client: TestClient) -> None:
    assert _error(_ask(client, question="x" * 1001)) == (422, "invalid_request")


def test_a_blank_question_is_rejected(client: TestClient) -> None:
    assert _error(_ask(client, question="   ")) == (422, "invalid_request")


def test_a_validation_error_does_not_echo_the_question(client: TestClient) -> None:
    question = "my-private-question " * 60

    response = _ask(client, question=question)

    assert "my-private-question" not in response.text


def test_a_validation_error_does_not_echo_unknown_field_names(client: TestClient) -> None:
    body = {"question": "q", "<script>evil</script>": 1}

    response = client.post(f"/v1/workspaces/{WS}/ask", json=body)

    assert "evil" not in response.text


def test_a_malformed_document_id_is_rejected(client: TestClient) -> None:
    response = client.delete(f"/v1/workspaces/{WS}/documents/not-hex")

    assert _error(response) == (422, "invalid_request")


def test_unknown_ask_fields_are_rejected(client: TestClient) -> None:
    assert _error(_ask(client, top_k=50)) == (422, "invalid_request")


# Body limits


def test_an_oversize_body_is_refused_by_content_length_before_reading() -> None:
    services = _services(max_bytes=1_000)
    with _client(services) as client:
        response = _upload(client, data=b"x" * 200_000)

    assert _error(response) == (413, "payload_too_large")
    assert services.library.list(WorkspaceId(WS)) == []


def test_an_oversize_body_without_content_length_is_cut_off() -> None:
    services = _services(max_bytes=1_000)

    def chunks() -> Iterator[bytes]:
        for _ in range(100):
            yield b"x" * 10_000

    with _client(services) as client:
        response = client.post(
            f"/v1/workspaces/{WS}/documents",
            content=chunks(),
            headers={"Content-Type": "multipart/form-data; boundary=b"},
        )

    assert _error(response) == (413, "payload_too_large")


def test_an_oversize_json_body_is_refused(client: TestClient) -> None:
    response = client.post(
        f"/v1/workspaces/{WS}/ask",
        content=b'{"question": "' + b"x" * 70_000 + b'"}',
        headers={"Content-Type": "application/json"},
    )

    assert _error(response) == (413, "payload_too_large")


# Rate limits and the daily cap


def test_the_daily_cap_returns_daily_limit_reached() -> None:
    with _client(_services(daily_cap=1)) as client:
        _ask(client)

        assert _error(_ask(client)) == (429, "daily_limit_reached")


def test_too_many_questions_from_one_ip_are_rate_limited() -> None:
    with _client(_services(asks_per_minute=1)) as client:
        _ask(client)

        response = _ask(client)

    assert _error(response) == (429, "rate_limited")
    assert int(response.headers["Retry-After"]) >= 1


def test_the_rate_limit_is_per_client_ip() -> None:
    with _client(_services(asks_per_minute=1)) as client:
        client.post(
            f"/v1/workspaces/{WS}/ask",
            json={"question": "q"},
            headers={"X-Forwarded-For": "203.0.113.1"},
        )

        response = client.post(
            f"/v1/workspaces/{WS}/ask",
            json={"question": "q"},
            headers={"X-Forwarded-For": "203.0.113.2"},
        )

    assert response.status_code == 200


def test_a_spoofed_leftmost_forwarded_for_does_not_evade_the_limit() -> None:
    with _client(_services(asks_per_minute=1)) as client:
        for spoofed in ("198.51.100.1", "198.51.100.2"):
            response = client.post(
                f"/v1/workspaces/{WS}/ask",
                json={"question": "q"},
                headers={"X-Forwarded-For": f"{spoofed}, 203.0.113.1"},
            )

    assert _error(response) == (429, "rate_limited")


def test_too_many_uploads_from_one_ip_are_rate_limited() -> None:
    with _client(_services(uploads_per_hour=1)) as client:
        _upload(client, "one.txt")

        assert _error(_upload(client, "two.txt")) == (429, "rate_limited")


# Sample workspace


def test_uploading_to_the_sample_workspace_needs_the_admin_key(client: TestClient) -> None:
    response = _upload(client, ws=SAMPLE_WS)

    assert _error(response) == (403, "sample_workspace_read_only")


def test_an_empty_admin_key_never_matches_an_empty_setting() -> None:
    with _client(_services(admin_key="")) as client:
        response = _upload(client, ws=SAMPLE_WS, headers={"X-Admin-Key": ""})

    assert _error(response) == (403, "sample_workspace_read_only")


def test_a_wrong_admin_key_is_refused(client: TestClient) -> None:
    response = _upload(client, ws=SAMPLE_WS, headers={"X-Admin-Key": "guess"})

    assert _error(response) == (403, "sample_workspace_read_only")


def test_the_admin_key_can_upload_to_the_sample_workspace(client: TestClient) -> None:
    response = _upload(client, ws=SAMPLE_WS, headers={"X-Admin-Key": ADMIN_KEY})

    assert response.status_code == 201


def test_deleting_from_the_sample_workspace_needs_the_admin_key(client: TestClient) -> None:
    added = _upload(client, ws=SAMPLE_WS, headers={"X-Admin-Key": ADMIN_KEY}).json()

    response = client.delete(f"/v1/workspaces/{SAMPLE_WS}/documents/{added['document_id']}")

    assert _error(response) == (403, "sample_workspace_read_only")


def test_anyone_can_ask_in_the_sample_workspace(client: TestClient) -> None:
    _upload(client, ws=SAMPLE_WS, headers={"X-Admin-Key": ADMIN_KEY})

    assert _ask(client, ws=SAMPLE_WS).status_code == 200


# Request IDs, CORS and logs


def test_an_error_body_carries_the_request_id_header(client: TestClient) -> None:
    response = client.get("/v1/workspaces/nope/documents")

    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


def test_an_unknown_route_uses_the_error_envelope(client: TestClient) -> None:
    assert _error(client.get("/v1/nothing")) == (404, "not_found")


def test_an_allowed_origin_gets_cors_headers_on_errors_too(client: TestClient) -> None:
    response = client.get(
        "/v1/workspaces/nope/documents", headers={"Origin": "https://docqa.example"}
    )

    assert response.headers["Access-Control-Allow-Origin"] == "https://docqa.example"


def test_another_origin_gets_no_cors_headers(client: TestClient) -> None:
    response = client.get(
        f"/v1/workspaces/{WS}/documents", headers={"Origin": "https://evil.example"}
    )

    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.fixture
def json_logs(capsys: pytest.CaptureFixture[str]) -> Iterator[pytest.CaptureFixture[str]]:
    """Restores the root logger after a test calls configure_logging. The test
    calls it itself, so its handler binds the stdout capsys is capturing."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        yield capsys
    finally:
        root.handlers, root.level = handlers, level


def test_each_request_logs_one_json_line_with_its_request_id(
    client: TestClient, json_logs: pytest.CaptureFixture[str]
) -> None:
    configure_logging()

    response = client.get(f"/v1/workspaces/{WS}/documents")

    entries = [json.loads(line) for line in json_logs.readouterr().out.splitlines()]
    access = [e for e in entries if e.get("path") == f"/v1/workspaces/{WS}/documents"]
    assert len(access) == 1
    assert access[0]["request_id"] == response.headers["X-Request-ID"]


def test_logs_never_contain_question_text(
    client: TestClient, json_logs: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    _upload(client)

    _ask(client, question="what is the secret-question-marker")

    assert "secret-question-marker" not in json_logs.readouterr().out
