"""Composition root: the only place that picks adapters and imports vendor SDKs (ADR-0008)."""

import os
from dataclasses import dataclass
from typing import Any, cast

import anthropic
import boto3  # pyright: ignore[reportMissingTypeStubs]  # boto3 ships no type stubs
import voyageai.error
from fastapi import FastAPI
from langchain_anthropic import ChatAnthropic
from langchain_core.embeddings import DeterministicFakeEmbedding, Embeddings
from langchain_voyageai import VoyageAIEmbeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool
from pydantic import SecretStr

from docqa.answering import Answerer, ClaudeModels, Grade, Models, OfflineModels
from docqa.corpus import ChunkStore, Corpus, MemoryChunkStore, PostgresChunkStore
from docqa.domain import Answer, Passage, WorkspaceId
from docqa.library import BlobStore, Library, MemoryBlobStore, S3BlobStore
from docqa.quota import MemoryQuotaStore, PostgresQuotaStore, Quota, QuotaStore
from docqa.server import Services, configure_logging, create_app
from docqa.settings import Settings

MAX_UPLOAD_BYTES = 10_000_000
MAX_DOCUMENTS = 20

# Vendor errors the server answers with 502 upstream_unavailable.
UPSTREAM_ERRORS: tuple[type[Exception], ...] = (anthropic.APIError, voyageai.error.VoyageError)


def _required(secret: SecretStr | None, name: str) -> SecretStr:
    if secret is None:  # Settings already rejects this in live mode
        raise ValueError(f"{name} is not set")
    return secret


def configure_tracing(settings: Settings) -> None:
    """LangSmith reads its config from the process environment, not from Settings.
    Tracing is on only when it is enabled and a key is set."""
    if not (settings.langsmith_tracing and settings.langsmith_api_key):
        os.environ["LANGSMITH_TRACING"] = "false"
        return
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key.get_secret_value()
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project


def build_embeddings(settings: Settings) -> Embeddings:
    """Voyage in live mode; a deterministic fake (no network) in memory mode."""
    if settings.docqa_adapters == "memory":
        return DeterministicFakeEmbedding(size=settings.docqa_embedding_dim)
    return VoyageAIEmbeddings(
        model=settings.docqa_embedding_model,
        output_dimension=settings.docqa_embedding_dim,
        api_key=_required(settings.voyage_api_key, "VOYAGE_API_KEY"),
        batch_size=128,
    )


def build_models(settings: Settings) -> ClaudeModels:
    """Sonnet writes; Haiku contextualizes, grades and rewrites (ADR-0005)."""
    writer = ChatAnthropic(
        model_name=settings.docqa_writer_model,
        max_tokens_to_sample=settings.docqa_writer_max_tokens,
        output_config={"effort": settings.docqa_writer_effort},
        api_key=_required(settings.anthropic_api_key, "ANTHROPIC_API_KEY"),
        timeout=None,
        stop=None,
    )
    small = ChatAnthropic(
        model_name=settings.docqa_small_model,
        max_tokens_to_sample=settings.docqa_small_max_tokens,
        output_config={"effort": settings.docqa_small_effort},
        api_key=_required(settings.anthropic_api_key, "ANTHROPIC_API_KEY"),
        timeout=None,
        stop=None,
    )
    return ClaudeModels(writer=writer, small=small)


# The Pydantic types at the top level of the answer graph's state, which checkpoints
# store (ADR-0009). Nested models (Answer's Citations) are rebuilt by validation and
# need no entry. With an explicit list, reviving a checkpoint imports only these
# classes, and LangGraph stops warning that its permissive default will be locked down.
# An unlisted type would come back as a plain dict. A test keeps this list in step
# with AnswerState.
CHECKPOINT_TYPES: tuple[type, ...] = (Answer, Grade, Passage)


def checkpoint_serde() -> JsonPlusSerializer:
    """The serializer for every checkpointer: production, memory mode and tests."""
    return JsonPlusSerializer(allowed_msgpack_modules=CHECKPOINT_TYPES)


def build_checkpointer(database_url: str) -> PostgresSaver:
    """PostgresSaver over its own small pool, with the connection settings
    PostgresSaver.from_conn_string uses. setup() creates its tables."""
    pool: ConnectionPool[Connection[DictRow]] = ConnectionPool(
        database_url,
        min_size=1,
        max_size=4,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    pool.open()
    saver = PostgresSaver(pool, serde=checkpoint_serde())
    saver.setup()
    return saver


def build_blobs(settings: Settings) -> BlobStore:
    if settings.docqa_adapters == "memory":
        return MemoryBlobStore()
    if not (settings.s3_bucket and settings.aws_region):
        raise ValueError("DOCQA_ADAPTERS=live needs S3_BUCKET and AWS_REGION for originals")
    # boto3 is untyped; S3BlobStore's S3Client protocol names the two calls it uses.
    client = cast(
        Any,
        boto3.client(  # pyright: ignore[reportUnknownMemberType]  # boto3 ships no types
            "s3",
            region_name=settings.aws_region,
            aws_access_key_id=_secret_or_none(settings.aws_access_key_id),
            aws_secret_access_key=_secret_or_none(settings.aws_secret_access_key),
        ),
    )
    return S3BlobStore(client, settings.s3_bucket)


def _secret_or_none(secret: SecretStr | None) -> str | None:
    """None lets boto3 fall back to its default credential chain."""
    return secret.get_secret_value() if secret is not None else None


@dataclass(frozen=True)
class Core:
    """The services without the HTTP layer: what evals and scripts drive in-process."""

    corpus: Corpus
    library: Library
    answerer: Answerer
    quota: Quota


def build_core(settings: Settings, *, max_upload_bytes: int = MAX_UPLOAD_BYTES) -> Core:
    """Every adapter for DOCQA_ADAPTERS: memory needs no network and no keys.
    Only the sample-workspace seed raises max_upload_bytes; the API keeps the default."""
    store: ChunkStore
    quota_store: QuotaStore
    checkpointer: BaseCheckpointSaver[str]
    models: Models
    if settings.docqa_adapters == "memory":
        store, quota_store = MemoryChunkStore(), MemoryQuotaStore()
        checkpointer = InMemorySaver(serde=checkpoint_serde())
        models = OfflineModels()
    else:
        url = _required(settings.database_url, "DATABASE_URL").get_secret_value()
        store = PostgresChunkStore.connect(url)  # applies schema.sql first (ADR-0015)
        quota_store = PostgresQuotaStore.connect(url)
        checkpointer = build_checkpointer(url)
        models = build_models(settings)

    corpus = Corpus(store, build_embeddings(settings))
    library = Library(
        corpus, build_blobs(settings), max_bytes=max_upload_bytes, max_documents=MAX_DOCUMENTS
    )
    answerer = Answerer(
        corpus,
        models,
        checkpointer,
        top_k=settings.docqa_top_k,
        max_rewrites=settings.docqa_max_rewrites,
    )
    quota = Quota(quota_store, settings.docqa_daily_question_cap)
    return Core(corpus=corpus, library=library, answerer=answerer, quota=quota)


def build_services(settings: Settings) -> Services:
    core = build_core(settings)
    sample = settings.docqa_sample_workspace
    return Services(
        version=settings.docqa_version,
        library=core.library,
        answerer=core.answerer,
        quota=core.quota,
        sample_workspace=WorkspaceId(str(sample)) if sample is not None else None,
        admin_key=settings.docqa_admin_key,
        cors_origins=settings.docqa_cors_origins,
        upstream_errors=UPSTREAM_ERRORS,
    )


def build_judge_model(settings: Settings) -> ChatAnthropic:
    """The evals' judge (ADR-0016: Sonnet at effort low by default). Evals only."""
    return ChatAnthropic(
        model_name=settings.docqa_judge_model,
        max_tokens_to_sample=4096,
        output_config={"effort": settings.docqa_judge_effort},
        api_key=_required(settings.anthropic_api_key, "ANTHROPIC_API_KEY"),
        timeout=None,
        stop=None,
    )


def app_from_env() -> FastAPI:
    """Uvicorn factory: `uvicorn --factory docqa.wiring:app_from_env`."""
    settings = Settings()
    configure_logging()
    configure_tracing(settings)
    return create_app(build_services(settings))
