# DocQA v2 API image. Build from backend/: docker build -t docqa-api .
# One lockfile for local, CI and Docker: dependencies come from uv.lock only.

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# Dependencies first, so code changes reuse this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# langchain-voyageai counts tokens with a Hugging Face tokenizer that it downloads
# on first use (about 7 MB). Bake it into the image so a cold start doesn't fetch it.
ARG EMBEDDING_MODEL=voyage-4-lite
ENV HF_HOME=/app/hf
RUN /app/.venv/bin/python -c "from tokenizers import Tokenizer; Tokenizer.from_pretrained('MongoDB/${EMBEDDING_MODEL}')"


FROM python:3.13-slim
RUN useradd --system --uid 10001 --no-create-home docqa
WORKDIR /app
COPY --from=build --chown=root:root /app/.venv /app/.venv
COPY --from=build --chown=docqa:docqa /app/hf /app/hf

ARG DOCQA_VERSION=dev
ENV PATH=/app/.venv/bin:$PATH \
    HF_HOME=/app/hf \
    PYTHONUNBUFFERED=1 \
    DOCQA_VERSION=$DOCQA_VERSION

USER docqa
EXPOSE 8000
# --no-access-log: the server's own middleware logs each request as JSON (without question text).
CMD ["uvicorn", "--factory", "docqa.wiring:app_from_env", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
