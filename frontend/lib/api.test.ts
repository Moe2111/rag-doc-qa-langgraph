import { describe, expect, it } from "vitest";

import { type Answer, ApiError, MAX_UPLOAD_BYTES, WAKE, createClient, describeError } from "./api";

const BASE = "https://api.example";
const WS = "00000000-0000-4000-8000-000000000001";

type Reply = Response | Error;
interface Call {
  method: string;
  url: string;
  body: unknown;
}

/** A fake fetch that answers from a queue per path, and a clock that sleep() advances. */
function harness(routes: Record<string, Reply[]>) {
  let clock = 0;
  const calls: Call[] = [];
  const fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const path = url.slice(BASE.length);
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : init?.body;
    calls.push({ method: init?.method ?? "GET", url, body });
    const queue = routes[path];
    const reply = queue?.length ? queue.shift()! : new Error(`no reply queued for ${path}`);
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const client = createClient({
    baseUrl: `${BASE}/`,
    fetch: fetch as typeof globalThis.fetch,
    now: () => clock,
    sleep: async (ms) => {
      clock += ms;
    },
  });
  return { client, calls, advance: (ms: number) => (clock += ms) };
}

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
const health = () => json(200, { status: "ok", version: "test" });
const apiError = (status: number, code: string, headers: Record<string, string> = {}) =>
  json(status, { error: { code, message: `server says ${code}`, request_id: "req-body" } }, headers);
const networkDown = () => new TypeError("Failed to fetch");
const answer = (threadId = "t1"): Answer => ({ thread_id: threadId, text: "Storms [1].", refused: false, citations: [] });

describe("errors", () => {
  it("parses the API's error envelope and Retry-After", async () => {
    const { client } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [apiError(429, "rate_limited", { "Retry-After": "12" })],
    });

    const err = await client.ask(WS, { question: "q" }).catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 429, code: "rate_limited", requestId: "req-body", retryAfterSeconds: 12 });
    expect(describeError(err).message).toBe("Too many requests. Try again in 12 s.");
  });

  it("falls back to the X-Request-ID header for a non-JSON error and shows it", async () => {
    const { client } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [new Response("<html>bad gateway</html>", { status: 500, headers: { "X-Request-ID": "req-header" } })],
    });

    const err = await client.ask(WS, { question: "q" }).catch((e: unknown) => e);

    expect(err).toMatchObject({ code: "bad_response", requestId: "req-header", wakeable: false });
    expect(describeError(err).requestId).toBe("req-header");
  });

  it("fails with not_configured when there is no API URL, at call time", async () => {
    const client = createClient({ baseUrl: "" });

    await expect(client.ensureAwake()).rejects.toMatchObject({ code: "not_configured" });
  });
});

describe("waking the API", () => {
  it("backs off and gives up at the deadline with a bounded number of probes", async () => {
    const { client, calls } = harness({ "/health": Array.from({ length: 50 }, networkDown) });

    await expect(client.ensureAwake()).rejects.toMatchObject({ code: "unreachable" });

    expect(calls.length).toBeGreaterThan(3);
    expect(calls.length).toBeLessThanOrEqual(Math.ceil(WAKE.deadlineMs / 1_000));
  });

  it("recovers when the API comes up, and treats a non-JSON 503 as asleep", async () => {
    const { client, calls } = harness({
      "/health": [networkDown(), new Response("starting", { status: 503 }), health()],
    });

    await client.ensureAwake();

    expect(calls).toHaveLength(3);
    expect(client.isWaking()).toBe(false);
  });

  it("skips the probe when the API answered recently, and probes again later", async () => {
    const { client, calls, advance } = harness({ "/health": [health(), health()] });

    await client.ensureAwake();
    advance(WAKE.freshMs - 1);
    await client.ensureAwake();
    advance(2);
    await client.ensureAwake();

    expect(calls).toHaveLength(2);
  });

  it("runs one probe for concurrent callers", async () => {
    const { client, calls } = harness({ "/health": [health()] });

    await Promise.all([client.ensureAwake(), client.ensureAwake(), client.ensureAwake()]);

    expect(calls).toHaveLength(1);
  });

  it("fails at once when /health answers with an API error", async () => {
    const { client, calls } = harness({ "/health": [apiError(404, "not_found")] });

    await expect(client.ensureAwake()).rejects.toMatchObject({ code: "not_found" });
    expect(calls).toHaveLength(1);
  });
});

describe("asking", () => {
  it("sends a question that fails on the network exactly once", async () => {
    const { client, calls } = harness({
      "/health": [health(), health()],
      [`/v1/workspaces/${WS}/ask`]: [networkDown(), json(200, answer())],
    });

    await expect(client.ask(WS, { question: "q" })).rejects.toMatchObject({ code: "unreachable" });

    expect(calls.filter((c) => c.url.endsWith("/ask"))).toHaveLength(1);
  });

  it("resends once without thread_id when the thread has expired", async () => {
    const { client, calls } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [apiError(404, "thread_not_found"), json(200, answer("t2"))],
    });

    const result = await client.ask(WS, { question: "q", threadId: "old" });

    expect(result).toEqual({ answer: answer("t2"), restarted: true });
    const asks = calls.filter((c) => c.url.endsWith("/ask"));
    expect(asks.map((c) => c.body)).toEqual([{ question: "q", thread_id: "old" }, { question: "q" }]);
  });

  it("does not resend a second time when the new thread also fails", async () => {
    const { client, calls } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [apiError(404, "thread_not_found"), apiError(404, "thread_not_found")],
    });

    await expect(client.ask(WS, { question: "q", threadId: "old" })).rejects.toMatchObject({ code: "thread_not_found" });
    expect(calls.filter((c) => c.url.endsWith("/ask"))).toHaveLength(2);
  });

  it("leaves document_ids out when no documents are selected, and sends them when some are", async () => {
    const { client, calls } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [json(200, answer()), json(200, answer())],
    });

    await client.ask(WS, { question: "q", documentIds: [] });
    await client.ask(WS, { question: "q", documentIds: ["d1"] });

    const asks = calls.filter((c) => c.url.endsWith("/ask"));
    expect(asks.map((c) => c.body)).toEqual([{ question: "q" }, { question: "q", document_ids: ["d1"] }]);
  });

  it("strips the base URL's trailing slash", async () => {
    const { client, calls } = harness({ "/health": [health()] });

    await client.ensureAwake();

    expect(calls[0].url).toBe(`${BASE}/health`);
  });

  it("rejects an answer in an unknown shape", async () => {
    const { client } = harness({
      "/health": [health()],
      [`/v1/workspaces/${WS}/ask`]: [json(200, { text: 1 })],
    });

    await expect(client.ask(WS, { question: "q" })).rejects.toMatchObject({ code: "bad_response" });
  });
});

describe("documents", () => {
  const listPath = `/v1/workspaces/${WS}/documents`;
  const doc = { document_id: "d1", name: "a.pdf", pages: 3, chunks: 4, content_hash: "h", uploaded_at: "2026-11-30T00:00:00Z" };

  it("retries a list once after waking the API", async () => {
    const { client, calls } = harness({
      "/health": [health(), health()],
      [listPath]: [networkDown(), json(200, { documents: [doc] })],
    });

    await expect(client.listDocuments(WS)).resolves.toEqual([doc]);
    expect(calls.filter((c) => c.url.endsWith("/documents"))).toHaveLength(2);
  });

  it("treats deleting a document that is already gone as done", async () => {
    const { client } = harness({
      "/health": [health()],
      [`${listPath}/d1`]: [apiError(404, "document_not_found")],
    });

    await expect(client.removeDocument(WS, "d1")).resolves.toBeUndefined();
  });

  it("rejects a file over the limit without sending it", async () => {
    const { client, calls } = harness({});
    const big = new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], "big.pdf", { type: "application/pdf" });

    await expect(client.addDocument(WS, big)).rejects.toMatchObject({ code: "file_too_large" });
    expect(calls).toHaveLength(0);
  });

  it("uploads once and returns the document's details", async () => {
    const { client, calls } = harness({ "/health": [health()], [listPath]: [json(201, doc)] });
    const file = new File(["hello"], "a.txt", { type: "text/plain" });

    await expect(client.addDocument(WS, file)).resolves.toEqual(doc);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });
});
