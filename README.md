# DocQA v2

[![CI](https://github.com/Moe2111/rag-doc-qa-langgraph/actions/workflows/ci.yml/badge.svg)](https://github.com/Moe2111/rag-doc-qa-langgraph/actions/workflows/ci.yml)

Ask questions about your documents and get answers with numbered citations to the exact page,
or a plain refusal. Never an uncited answer.

DocQA v2 rebuilds [rag-doc-qa](https://github.com/Moe2111/rag-doc-qa) (v1, a from-scratch
Next.js app) as a Python service on LangGraph, Postgres/pgvector and FastAPI, deployed to Azure
Container Apps. It fixes v1's limits (no conversation memory, no deletion, one shared corpus)
and measures both versions on the same 40-question eval set.

## Try it

**Open the UI: https://rag-doc-qa-langgraph.vercel.app**. Pick the sample documents (NIST CSF 2.0,
NIST AI RMF 1.0 and the OWASP Top 10 for LLM Applications 2025) or upload your own, ask, and
follow the `[n]` links to the cited pages. The API sleeps when idle, so the first load can take up
to a minute.

The API is live at **https://ca-docqa-api.mangoocean-f6ea863a.spaincentral.azurecontainerapps.io**,
usable from any HTTP client. A read-only sample workspace holds the eval corpus.

```sh
API=https://ca-docqa-api.mangoocean-f6ea863a.spaincentral.azurecontainerapps.io
SAMPLE=dede8255-fc68-4aea-a810-0790fd93840a

curl $API/health                                   # the first call after idle wakes the app
curl $API/v1/workspaces/$SAMPLE/documents
curl -H "Content-Type: application/json" \
  -d '{"question": "What are the four CSF Tiers?"}' \
  $API/v1/workspaces/$SAMPLE/ask
```

Ask a follow-up by sending the `thread_id` from the answer. To use your own documents, make up a
UUID4 workspace and upload to it. Questions are capped at 100 a day across all users, so `/ask`
may answer `429 daily_limit_reached`.

## Results

Same golden set, same judge (`claude-sonnet-5-5`). Full write-up: [`evals/RESULTS.md`](evals/RESULTS.md).

| Metric | v2 | v1 |
|---|---|---|
| Refusal precision / recall | **87%** / 100% | 81% / 100% |
| Answerable questions answered | **93%** | 89% |
| Correctness | **78%** | 70% |
| Follow-up questions handled right | **80%** | 40% |
| Faithfulness to the full cited passages | 100% | not measurable |
| Citations on a correct page | 90% | v1 has no pages |
| Latency p50 / p95 | 5.2 s / **7.2 s** | **3.4 s** / 9.9 s |

Both systems refused every unanswerable question. v2 wins on follow-ups (it has memory), false
refusals and checkability; v1 is faster at the median because it makes one model call. Both
score 57% on multi-part questions, which is the next thing to fix.

## How it works

```mermaid
flowchart TD
    C[Next.js UI on Vercel, or any HTTP client] -->|HTTPS JSON| S[server: FastAPI]
    S --> L[library]
    S --> A[answering]
    S --> Q[quota]
    L --> CO[corpus]
    A --> CO
    L -.-> B[(S3 originals)]
    CO -.-> V[Voyage embeddings]
    CO -.-> P[(Postgres + pgvector)]
    A -.-> M[Claude Sonnet 5.5 / Haiku 5.5]
    A -.-> K[(PostgresSaver threads)]
    Q -.-> P
    K -.-> P
```

Three modules (library, corpus, answering) each sit behind one small class, and a thin
FastAPI layer calls them. Dashed edges are ports: each has a real adapter and an in-memory one,
so the whole service runs offline with no keys.

Answering is an explicit LangGraph state graph, not a free agent:

```mermaid
flowchart TD
    START((start)) --> contextualize
    contextualize --> retrieve
    retrieve --> grade
    grade -->|sufficient| write
    grade -->|weak, no rewrite yet| rewrite
    grade -->|weak after a rewrite| refuse
    rewrite --> retrieve
    write --> check
    check -->|valid| END((end))
    check -->|invalid| refuse
    refuse --> END
```

- **contextualize** (Haiku) turns a follow-up into a standalone question from the thread's history.
- **retrieve** takes the top 4 passages from pgvector, optionally limited to named documents.
- **grade** (Haiku, structured output) decides whether the passages are enough, and which help.
- **rewrite** (Haiku) tries one new search query; there is never a second.
- **write** (Sonnet) answers from the relevant passages only, with `[n]` after each claim.
- **check** is plain code: no markers, a marker that points at nothing, or `NO_ANSWER` all become
  the fixed refusal. The model can't talk its way past it.

Cost per question is bounded at 2 searches and 5 Claude calls. Threads live in Postgres
(`PostgresSaver`), keyed by workspace, so a conversation survives restarts and can't be reached
from another workspace.

## API

| Method and path | Does |
|---|---|
| `GET /health` | Status and deployed version |
| `POST /v1/workspaces/{ws}/documents` | Upload a PDF, TXT or Markdown file (multipart `file`, up to 10 MB) |
| `GET /v1/workspaces/{ws}/documents` | List the workspace's documents |
| `DELETE /v1/workspaces/{ws}/documents/{document_id}` | Delete one |
| `POST /v1/workspaces/{ws}/ask` | `{question, thread_id?, document_ids?}` → an answer with citations, or a refusal |

`ws` is a UUID4 the client makes up. Errors are `{"error": {"code", "message", "request_id"}}`
with a stable code ([ADR-0018](docs/adr/0018-http-error-codes-and-limits.md)).

## Run it locally

Needs [uv](https://docs.astral.sh/uv/). Memory mode uses in-memory adapters, a fake embedder and
offline models: no keys, no network, no cost.

```sh
cd backend
uv sync
DOCQA_ADAPTERS=memory uv run uvicorn --factory docqa.wiring:app_from_env --reload
```

```sh
WS=$(python -c "import uuid; print(uuid.uuid4())")
curl -F "file=@notes.txt;type=text/plain" localhost:8000/v1/workspaces/$WS/documents
curl -H "Content-Type: application/json" -d '{"question": "What do the notes say?"}' \
  localhost:8000/v1/workspaces/$WS/ask
```

With real keys in `backend/.env` (see the variables in
[ARCHITECTURE.md](docs/ARCHITECTURE.md#tech-stack-and-configuration)) and `DOCQA_ADAPTERS=live`,
the same command runs against Postgres, Voyage and Claude.

The UI (`frontend/`, Next.js) runs against that local API. Allow its origin when starting the
backend, then:

```sh
# backend/:  add DOCQA_CORS_ORIGINS='["http://localhost:3000"]' to the uvicorn command above
cd frontend
cp .env.example .env.local     # NEXT_PUBLIC_DOCQA_API_URL=http://localhost:8000
npm ci && npm run dev          # http://localhost:3000
```

## Tests and gates

```sh
cd backend
uv run ruff format --check . && uv run ruff check .
uv run pyright                 # strict
uv run lint-imports            # module layers; only wiring reads settings
uv run pytest -W error         # Postgres contract tests need DOCQA_TEST_DATABASE_URL

cd frontend
npm run lint && npm run typecheck && npm test && npm run build
```

Unit tests run offline against the memory adapters and scripted models, so refusal routing and
citation checks are proven without a model. The Postgres adapter runs the same contract suite
against a real pgvector container in CI, including workspace isolation. Evals
(`backend/evals/`) are run by hand because they spend credit. The UI's API client (error codes,
the cold-start wake-up, not resending a question after a failure) and its citation rendering have
vitest tests.

## Design decisions

Every hard-to-reverse choice is an ADR in [`docs/adr/`](docs/adr/). The ones that shape the
system most:

- [0003](docs/adr/0003-explicit-langgraph-graph.md): an explicit graph, not an agent, so refusal is enforced by routing and testable offline.
- [0006](docs/adr/0006-code-checked-citations.md): numbered citations checked in code, with v1's fixed refusal sentence.
- [0007](docs/adr/0007-workspace-isolation.md): workspace isolation by `workspace_id` in every key and query.
- [0008](docs/adr/0008-ports-and-adapters.md): ports with real and in-memory adapters.
- [0009](docs/adr/0009-postgres-checkpointer-threads.md): threads in `PostgresSaver`.
- [0013](docs/adr/0013-postgres-pgvector.md): Postgres + pgvector instead of Pinecone.
- [0016](docs/adr/0016-cost-controls.md): cost controls for a prepaid balance.

The full design is in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); operations in
[`docs/RUNBOOK.md`](docs/RUNBOOK.md).

## Limitations

- **A workspace is a capability link, not authentication.** Anyone with the UUID can read and
  change that workspace. There are no user accounts.
- **Rate limits are per replica and in memory.** A scale to zero resets them; the global daily
  question cap lives in Postgres and is the hard ceiling.
- **Cold starts.** The API scales to zero, so the first request after idle is slow.
- **Multi-part questions** score 57%: with 4 passages, the page one part needs is often not
  retrieved, and the system refuses or answers only part.
- **No OCR**: image-only PDFs are rejected. **No streaming**: answers arrive whole.
- **The database** accepts traffic from Azure services generally, behind TLS and a strong
  password. Fine for a demo with public documents; private networking is phase 2.
- **Your workspace lives in this browser.** The UI keeps its ID in local storage: clearing it
  loses access, while the documents stay on the server. Conversations aren't kept across reloads.

## Repo layout

```
backend/src/docqa/    library, corpus, answering, quota, server, wiring
backend/tests/        unit tests and the Postgres contract suite
backend/evals/        golden-set runner, scoring, judges, v1 baseline
evals/                corpus PDFs, golden.jsonl, results, RESULTS.md
docs/                 ARCHITECTURE, ADRs, GLOSSARY, CODING_STANDARDS, RUNBOOK
frontend/             Next.js UI: page, components, typed API client
infra/                Azure bootstrap
```
