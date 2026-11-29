# ADR-0018: HTTP error codes, canonical workspace IDs and request limits

- Status: accepted
- Date: 2026-11-29
- Details: docs/ARCHITECTURE.md (Endpoints, Errors, Tech stack)

## Context

The endpoints table named status codes but only some error codes, and the UI will branch on `error.code`. T5 also had to settle details the design left open: how a workspace ID is spelled, what deleting an unknown document returns, how oversize bodies without a `Content-Length` are stopped, and whether `slowapi` fits sync handlers under pyright strict.

## Decision

- **Error codes** are part of the API contract: `invalid_request` and `invalid_workspace` (422), `invalid_file_name` (400), `payload_too_large` (413, the request body) and `file_too_large` (413, the file), `unsupported_file_type` (415), `no_text_found` (422), `workspace_full` (409), `sample_workspace_read_only` (403), `document_not_found` and `thread_not_found` (404), `rate_limited` (429, with `Retry-After`) and `daily_limit_reached` (429), `upstream_unavailable` (502), `internal_error` (500), and for routing errors `bad_request` (400, unreadable body), `not_found` (404, unknown route), `method_not_allowed` (405) and `http_error` (any other). Messages are fixed strings chosen by the server, never exception text or request input; a 422 names only known field names, never client-sent keys or values.
- **Workspace IDs are canonicalized** to lowercase hyphenated UUID4 before use. Document IDs hash the workspace string, so `ABC…` and `abc…` would otherwise be two sets of document IDs over one Postgres `uuid`.
- **Deleting an unknown document is `404 document_not_found`**: `Library.remove` raises `DocumentNotFound` instead of returning silently.
- **Body limits:** a `Content-Length` over the limit is refused before reading; a body without one is counted as it arrives and cut off at the limit. Uploads may send 10 MB plus 64 KiB of multipart framing; everything else 64 KiB.
- **Per-IP limits** use a small in-process sliding window in `server`, not `slowapi`. The client is the rightmost `X-Forwarded-For` entry (the one Container Apps ingress appends), else the socket peer. Admin-key uploads are not rate-limited. A blank `DOCQA_ADMIN_KEY` counts as unset, so an empty header can never match it.
- **The daily cap is the one query without `workspace_id`.** `daily_usage` is global by design (ADR-0016), an intended exception to ADR-0007's every-query rule. The cap is taken before `Answerer.ask`, so a `thread_not_found` reply also counts; a client can burn the cap just as fast with valid questions, and the per-IP limit bounds both.
- **Upstream failures** (`anthropic.APIError`, `voyageai.error.VoyageError`) become 502. `wiring` passes these types to the server, so `server` imports no vendor SDK.

## Consequences

The UI can rely on a stable set of codes; renaming one is a contract change. Rate limits are per replica, so with max 2 replicas a client can get up to twice the limit; the global daily cap is the hard ceiling. Trusting the rightmost `X-Forwarded-For` is only right behind a proxy that appends it: this was planned for T5 but needs the deployed ingress, so it moves to T7 (verify there before relying on the limits), and the container must never be exposed directly.
