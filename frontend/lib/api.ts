// The only module that talks to the DocQA v2 API. Types mirror backend/src/docqa/domain.py;
// error codes are the contract in ADR-0018. Requests that spend credit (ask, upload) are
// sent exactly once: cold starts are absorbed by a free /health probe beforehand.

export type DocumentId = string;

export interface DocumentInfo {
  document_id: DocumentId;
  name: string;
  pages: number;
  chunks: number;
  content_hash: string;
  uploaded_at: string;
}

export interface Citation {
  n: number;
  document_id: DocumentId;
  name: string;
  page: number | null;
  snippet: string; // the first 200 characters of the cited passage
}

export interface Answer {
  thread_id: string;
  text: string;
  refused: boolean;
  citations: Citation[];
}

export const SERVER_ERROR_CODES = [
  "invalid_workspace",
  "invalid_file_name",
  "invalid_request",
  "bad_request",
  "payload_too_large",
  "file_too_large",
  "unsupported_file_type",
  "no_text_found",
  "workspace_full",
  "sample_workspace_read_only",
  "document_not_found",
  "thread_not_found",
  "not_found",
  "method_not_allowed",
  "rate_limited",
  "daily_limit_reached",
  "upstream_unavailable",
  "internal_error",
  "http_error",
] as const;
export type ServerErrorCode = (typeof SERVER_ERROR_CODES)[number];

/** Failures the browser sees without a server error body. Never confused with contract codes. */
export type ClientErrorCode = "unreachable" | "timeout" | "bad_response" | "not_configured";

export class ApiError extends Error {
  constructor(
    readonly status: number, // 0 when no HTTP response arrived
    readonly code: ServerErrorCode | ClientErrorCode | (string & {}),
    message: string,
    readonly requestId: string | null = null,
    readonly retryAfterSeconds: number | null = null,
    /** True when the API may just be asleep (scaled to zero), so waking it can help. */
    readonly wakeable = false,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export const MAX_UPLOAD_BYTES = 10_000_000; // the API's limit; checked before sending
export const MAX_QUESTION_CHARS = 1_000;

export const WAKE = {
  freshMs: 240_000, // no probe if the API answered this recently
  deadlineMs: 90_000, // give up waking after this long
  probeTimeoutMs: 15_000,
  backoffMs: [1_000, 2_000, 4_000, 8_000], // then 8 s each
} as const;

// Uploads stop under Azure's 240 s ingress limit, so the client, not the ingress, decides they
// timed out.
export const TIMEOUT_MS = { read: 30_000, upload: 225_000, ask: 120_000 } as const;

/** AbortSignal.timeout, with a fallback for browsers that lack it (Safari before 16). */
function timeoutSignal(ms: number): AbortSignal {
  if (typeof AbortSignal.timeout === "function") return AbortSignal.timeout(ms);
  const controller = new AbortController();
  setTimeout(() => controller.abort(new DOMException("timed out", "TimeoutError")), ms);
  return controller.signal;
}

interface Deps {
  baseUrl: string;
  fetch?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
  now?: () => number;
}

export interface AskInput {
  question: string;
  threadId?: string | null;
  documentIds?: DocumentId[];
}

export interface AskResult {
  answer: Answer;
  /** The thread had expired, so the question was asked in a new one. */
  restarted: boolean;
}

export function createClient(deps: Deps) {
  const baseUrl = deps.baseUrl.replace(/\/+$/, "");
  const doFetch: typeof fetch = deps.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const sleep = deps.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const now = deps.now ?? (() => Date.now());

  let lastAlive: number | null = null;
  let probe: Promise<void> | null = null;
  let waking = false;
  const listeners = new Set<() => void>();

  function setWaking(value: boolean) {
    if (waking === value) return;
    waking = value;
    listeners.forEach((l) => l());
  }

  async function send(
    method: string,
    path: string,
    timeoutMs: number,
    body?: BodyInit,
    json = false,
  ): Promise<Response> {
    if (!baseUrl) {
      throw new ApiError(0, "not_configured", "This site has no API URL configured.");
    }
    let res: Response;
    try {
      res = await doFetch(`${baseUrl}${path}`, {
        method,
        body,
        headers: json ? { "Content-Type": "application/json" } : undefined,
        signal: timeoutSignal(timeoutMs),
      });
    } catch (err) {
      const name = err instanceof Error ? err.name : "";
      if (name === "TimeoutError" || name === "AbortError") {
        throw new ApiError(0, "timeout", "The API took too long to answer.", null, null, true);
      }
      // A network failure, a CORS refusal and a cold-start 503 from the ingress (which has no
      // CORS headers) all look the same to the browser.
      throw new ApiError(0, "unreachable", "Couldn't reach the API.", null, null, true);
    }
    if (res.ok) {
      lastAlive = now();
      return res;
    }
    throw await toError(res);
  }

  async function toError(res: Response): Promise<ApiError> {
    const headerId = res.headers.get("X-Request-ID");
    const retry = Number.parseInt(res.headers.get("Retry-After") ?? "", 10);
    const retryAfter = Number.isFinite(retry) ? retry : null;
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      // A platform page (cold start, gateway timeout) rather than the API's JSON.
    }
    const error = isRecord(body) && isRecord(body.error) ? body.error : null;
    if (error && typeof error.code === "string" && typeof error.message === "string") {
      lastAlive = now(); // the API itself answered
      const requestId = typeof error.request_id === "string" ? error.request_id : headerId;
      return new ApiError(res.status, error.code, error.message, requestId, retryAfter);
    }
    const wakeable = res.status === 502 || res.status === 503 || res.status === 504;
    return new ApiError(
      res.status,
      "bad_response",
      `The API answered with HTTP ${res.status}.`,
      headerId,
      retryAfter,
      wakeable,
    );
  }

  /** Wake the API if it may be asleep: probe /health with backoff, up to WAKE.deadlineMs. */
  function ensureAwake(force = false): Promise<void> {
    if (!force && lastAlive !== null && now() - lastAlive < WAKE.freshMs) {
      return Promise.resolve();
    }
    probe ??= wake().finally(() => {
      probe = null;
      setWaking(false);
    });
    return probe;
  }

  async function wake(): Promise<void> {
    const started = now();
    for (let attempt = 0; ; attempt++) {
      try {
        await send("GET", "/health", WAKE.probeTimeoutMs);
        return;
      } catch (err) {
        if (!(err instanceof ApiError) || !err.wakeable) throw err;
        setWaking(true);
        const delay = WAKE.backoffMs[Math.min(attempt, WAKE.backoffMs.length - 1)];
        if (now() - started + delay >= WAKE.deadlineMs) {
          throw new ApiError(0, "unreachable", "The API didn't wake up.", null, null, true);
        }
        await sleep(delay);
      }
    }
  }

  /** For reads and deletes, which are safe to send twice. */
  async function withWakeRetry<T>(call: () => Promise<T>): Promise<T> {
    await ensureAwake();
    try {
      return await call();
    } catch (err) {
      if (!(err instanceof ApiError) || !err.wakeable) throw err;
      await ensureAwake(true);
      return call();
    }
  }

  async function readJson(res: Response): Promise<unknown> {
    try {
      return await res.json();
    } catch {
      throw new ApiError(res.status, "bad_response", "The API sent a response that isn't JSON.");
    }
  }

  const ws = (workspaceId: string) => `/v1/workspaces/${encodeURIComponent(workspaceId)}`;

  async function askOnce(workspaceId: string, input: AskInput): Promise<Answer> {
    const body = {
      question: input.question,
      ...(input.threadId ? { thread_id: input.threadId } : {}),
      // The API rejects an empty list; no list means every document.
      ...(input.documentIds?.length ? { document_ids: input.documentIds } : {}),
    };
    const res = await send("POST", `${ws(workspaceId)}/ask`, TIMEOUT_MS.ask, JSON.stringify(body), true);
    const answer = await readJson(res);
    if (!isAnswer(answer)) {
      throw new ApiError(res.status, "bad_response", "The API sent an answer in an unknown shape.");
    }
    return answer;
  }

  return {
    ensureAwake,
    isWaking: () => waking,
    subscribeWaking(listener: () => void) {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },

    listDocuments(workspaceId: string): Promise<DocumentInfo[]> {
      return withWakeRetry(async () => {
        const res = await send("GET", `${ws(workspaceId)}/documents`, TIMEOUT_MS.read);
        const body = await readJson(res);
        if (!isRecord(body) || !Array.isArray(body.documents) || !body.documents.every(isDocumentInfo)) {
          throw new ApiError(res.status, "bad_response", "The API sent a document list in an unknown shape.");
        }
        return body.documents;
      });
    },

    /** Resolves when the document is gone, including when it already was. */
    removeDocument(workspaceId: string, documentId: DocumentId): Promise<void> {
      return withWakeRetry(async () => {
        try {
          await send("DELETE", `${ws(workspaceId)}/documents/${encodeURIComponent(documentId)}`, TIMEOUT_MS.read);
        } catch (err) {
          if (err instanceof ApiError && err.code === "document_not_found") return;
          throw err;
        }
      });
    },

    /** Sent once. A timeout may still have succeeded: re-list the documents to find out. */
    async addDocument(workspaceId: string, file: File): Promise<DocumentInfo> {
      if (file.size > MAX_UPLOAD_BYTES) {
        // Checked here: the API rejects by Content-Length before reading, which browsers often
        // report as a dropped connection rather than a 413.
        throw new ApiError(413, "file_too_large", "The file is over the size limit.");
      }
      await ensureAwake();
      const form = new FormData();
      form.append("file", file);
      const res = await send("POST", `${ws(workspaceId)}/documents`, TIMEOUT_MS.upload, form);
      const info = await readJson(res);
      if (!isDocumentInfo(info)) {
        throw new ApiError(res.status, "bad_response", "The API sent document details in an unknown shape.");
      }
      return info;
    },

    /** Sent once. The one resend: a new thread when the old one has expired (ADR-0009), which counts
   * against the daily cap again. */
    async ask(workspaceId: string, input: AskInput): Promise<AskResult> {
      await ensureAwake();
      try {
        return { answer: await askOnce(workspaceId, input), restarted: false };
      } catch (err) {
        if (err instanceof ApiError && err.code === "thread_not_found" && input.threadId) {
          return { answer: await askOnce(workspaceId, { ...input, threadId: null }), restarted: true };
        }
        throw err;
      }
    },
  };
}

export type ApiClient = ReturnType<typeof createClient>;

// Referenced literally so Next inlines it into the browser bundle at build time.
export const api = createClient({ baseUrl: process.env.NEXT_PUBLIC_DOCQA_API_URL ?? "" });

/** What to show for a failure: the API's fixed message (ADR-0018) unless a clearer one helps. */
export function describeError(err: unknown): { message: string; requestId: string | null } {
  if (!(err instanceof ApiError)) {
    return { message: "Something went wrong.", requestId: null };
  }
  const known = (SERVER_ERROR_CODES as readonly string[]).includes(err.code);
  const showId = err.status >= 500 || (err.status > 0 && !known);
  const requestId = showId ? err.requestId : null;
  switch (err.code) {
    case "not_configured":
      return { message: "This site has no API URL configured.", requestId };
    case "unreachable":
      return {
        message: "Couldn't reach the API. If this keeps happening, the API may not allow this site (CORS).",
        requestId,
      };
    case "rate_limited":
      return {
        message:
          err.retryAfterSeconds !== null
            ? `Too many requests. Try again in ${err.retryAfterSeconds} s.`
            : "Too many requests. Try again shortly.",
        requestId,
      };
    case "sample_workspace_read_only":
      return { message: "The sample documents are read-only. Switch to My documents to add your own.", requestId };
    case "file_too_large":
    case "payload_too_large":
      return { message: "That file is over the 10 MB limit.", requestId };
    case "document_not_found":
      return { message: "That document is already gone.", requestId };
    default:
      return { message: err.message, requestId };
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isCitation(value: unknown): value is Citation {
  return (
    isRecord(value) &&
    typeof value.n === "number" &&
    typeof value.name === "string" &&
    typeof value.snippet === "string" &&
    (value.page === null || typeof value.page === "number")
  );
}

function isAnswer(value: unknown): value is Answer {
  return (
    isRecord(value) &&
    typeof value.thread_id === "string" &&
    typeof value.text === "string" &&
    typeof value.refused === "boolean" &&
    Array.isArray(value.citations) &&
    value.citations.every(isCitation)
  );
}

function isDocumentInfo(value: unknown): value is DocumentInfo {
  return (
    isRecord(value) &&
    typeof value.document_id === "string" &&
    typeof value.name === "string" &&
    typeof value.pages === "number"
  );
}
