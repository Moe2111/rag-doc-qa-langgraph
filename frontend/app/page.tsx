"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { DocumentPanel } from "@/components/DocumentPanel";
import type { ShownError } from "@/components/ErrorLine";
import { ThreadView, type Turn } from "@/components/ThreadView";
import { WorkspaceSwitch } from "@/components/WorkspaceSwitch";
import { ApiError, MAX_QUESTION_CHARS, api, describeError, type DocumentId, type DocumentInfo } from "@/lib/api";
import { SAMPLE_WORKSPACE, getPrefs, setView, subscribePrefs, type View } from "@/lib/workspace";

// From the golden set (evals/golden.jsonl); the last one shows a refusal.
const SAMPLE_STARTERS = [
  "What are the four CSF Tiers?",
  "How does the AI RMF define risk?",
  "What is a Denial of Wallet attack?",
  "What is the maximum fine under the EU AI Act for prohibited AI practices?",
];
const OWN_STARTERS = ["What is this document about?", "Summarise the main argument", "What are the key findings?"];

type Docs = { workspace: string; documents: DocumentInfo[] } | { workspace: string; error: ShownError };
type Thread = { threadId: string | null; turns: Turn[] };
const NEW_THREAD: Thread = { threadId: null, turns: [] };

export default function Home() {
  const prefs = useSyncExternalStore(subscribePrefs, getPrefs, () => null);
  const waking = useSyncExternalStore(api.subscribeWaking, api.isWaking, () => false);
  const view: View | null = prefs?.view ?? null;
  const workspace = prefs ? (view === "sample" && SAMPLE_WORKSPACE ? SAMPLE_WORKSPACE : prefs.ownWorkspace) : null;
  const readOnly = workspace !== null && workspace === SAMPLE_WORKSPACE;

  const [docs, setDocs] = useState<Docs | null>(null);
  const [reloads, setReloads] = useState(0);
  const [selected, setSelected] = useState<DocumentId[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<ShownError | null>(null);
  const [removing, setRemoving] = useState<DocumentId | null>(null);

  const [question, setQuestion] = useState("");
  const [thread, setThread] = useState<Thread>(NEW_THREAD);
  const [pending, setPending] = useState<string | null>(null);
  const [askError, setAskError] = useState<ShownError | null>(null);

  // Bumped on every workspace switch or new conversation, so late replies for the old one are dropped.
  const generation = useRef(0);
  const endOfThread = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!workspace) return;
    let ignore = false;
    api.listDocuments(workspace).then(
      (documents) => !ignore && setDocs({ workspace, documents }),
      (err: unknown) => !ignore && setDocs({ workspace, error: describeError(err) }),
    );
    return () => {
      ignore = true;
    };
  }, [workspace, reloads]);

  // Keep the newest answer in view as the conversation grows.
  useEffect(() => {
    endOfThread.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [thread.turns.length, pending]);

  const current = docs?.workspace === workspace ? docs : null;
  const documents = current && "documents" in current ? current.documents : null;
  const loadError = current && "error" in current ? current.error : null;
  const canAsk = (documents?.length ?? 0) > 0;

  function switchView(next: View) {
    generation.current++;
    setView(next);
    setThread(NEW_THREAD);
    setSelected([]);
    setPending(null);
    setAskError(null);
    setUploadError(null);
  }

  function newConversation() {
    generation.current++;
    setThread(NEW_THREAD);
    setAskError(null);
  }

  async function ask(text: string) {
    const trimmed = text.trim();
    if (!trimmed || pending !== null || !workspace || !canAsk) return;
    const gen = generation.current;
    setPending(trimmed);
    setAskError(null);
    setQuestion("");
    try {
      const { answer, restarted } = await api.ask(workspace, {
        question: trimmed,
        threadId: thread.threadId,
        documentIds: selected,
      });
      if (gen !== generation.current) return;
      setThread((t) => ({ threadId: answer.thread_id, turns: [...t.turns, { question: trimmed, answer, restarted }] }));
    } catch (err) {
      if (gen !== generation.current) return;
      setAskError(describeError(err));
      setQuestion(trimmed); // put it back so it can be resent
    } finally {
      if (gen === generation.current) setPending(null);
    }
  }

  async function upload(file: File) {
    if (!workspace || readOnly) return;
    setUploading(true);
    setUploadError(null);
    try {
      const info = await api.addDocument(workspace, file);
      setDocs((d) =>
        d && d.workspace === workspace && "documents" in d
          ? { workspace, documents: [...d.documents.filter((x) => x.document_id !== info.document_id), info] }
          : d,
      );
    } catch (err) {
      setUploadError(describeError(err));
      // A timed-out upload may still have finished on the server.
      if (err instanceof ApiError && err.code === "timeout") setReloads((n) => n + 1);
    } finally {
      setUploading(false);
    }
  }

  async function remove(doc: DocumentInfo) {
    if (!workspace || readOnly) return;
    if (!window.confirm(`Delete ${doc.name}? This can't be undone.`)) return;
    setRemoving(doc.document_id);
    setUploadError(null);
    try {
      await api.removeDocument(workspace, doc.document_id);
      setDocs((d) =>
        d && d.workspace === workspace && "documents" in d
          ? { workspace, documents: d.documents.filter((x) => x.document_id !== doc.document_id) }
          : d,
      );
      setSelected((s) => s.filter((id) => id !== doc.document_id));
    } catch (err) {
      setUploadError(describeError(err));
    } finally {
      setRemoving(null);
    }
  }

  function toggle(documentId: DocumentId) {
    setSelected((s) => (s.includes(documentId) ? s.filter((id) => id !== documentId) : [...s, documentId]));
  }

  const started = thread.turns.length > 0 || pending !== null;

  return (
    <div className="flex flex-1 justify-center bg-stone-50 px-4 pb-32 pt-12 dark:bg-neutral-950 sm:px-6">
      <main className="flex w-full max-w-2xl flex-col gap-10">
        <header className="flex flex-col gap-3">
          <div className="flex items-center gap-2.5">
            <span aria-hidden className="h-5 w-1 rounded-full bg-teal-700 dark:bg-teal-500" />
            <h1 className="text-[1.75rem] font-semibold leading-none tracking-tight text-neutral-900 dark:text-neutral-50">
              Document Q&amp;A
            </h1>
          </div>
          <p className="text-[0.9375rem] leading-6 text-neutral-600 dark:text-neutral-400">
            Ask questions about documents and get answers built{" "}
            <span className="text-neutral-900 dark:text-neutral-100">only from what they actually say</span>, with
            numbered citations to the page — or a plain refusal.
          </p>
        </header>

        {waking && (
          <p
            role="status"
            className="rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-[0.8125rem] leading-5 text-amber-900 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-300"
          >
            Waking up the API. It sleeps when idle, so this can take up to a minute.
          </p>
        )}

        {!started && (
          <section className="grid gap-px overflow-hidden rounded-xl border border-neutral-200 bg-neutral-200 dark:border-neutral-800 dark:bg-neutral-800 sm:grid-cols-3">
            {[
              { n: "1", title: "Pick documents", body: "Use the sample set, or upload a PDF, TXT or Markdown file of your own." },
              { n: "2", title: "Ask", body: "Your question is matched against their passages by meaning. Follow-ups remember the conversation." },
              { n: "3", title: "Check the citation", body: "Each claim carries [n], pointing at the document, page and passage it came from." },
            ].map((step) => (
              <div key={step.n} className="flex flex-col gap-1.5 bg-white p-4 dark:bg-neutral-900">
                <span className="text-[0.6875rem] font-medium uppercase tracking-wider text-teal-800 dark:text-teal-500">
                  {step.n}. {step.title}
                </span>
                <p className="text-[0.8125rem] leading-5 text-neutral-600 dark:text-neutral-400">{step.body}</p>
              </div>
            ))}
          </section>
        )}

        {prefs && SAMPLE_WORKSPACE && (
          <WorkspaceSwitch view={prefs.view} ownWorkspace={prefs.ownWorkspace} onChange={switchView} />
        )}

        {prefs && (
          <DocumentPanel
            readOnly={readOnly}
            documents={documents}
            loadError={loadError}
            selected={selected}
            uploading={uploading}
            uploadError={uploadError}
            removing={removing}
            onUpload={upload}
            onToggle={toggle}
            onRemove={remove}
          />
        )}

        {!started && (
          <section className="flex flex-col gap-2.5 rounded-xl border border-neutral-200 bg-white p-5 dark:border-neutral-800 dark:bg-neutral-900/40">
            <h2 className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">What to expect</h2>
            <ul className="flex flex-col gap-2 text-[0.8125rem] leading-5 text-neutral-600 dark:text-neutral-400">
              <li>
                <span className="text-neutral-800 dark:text-neutral-200">Answers take a few seconds.</span>{" "}
                The passages
                are retrieved, graded for relevance, then sent to Claude, and every citation is checked in code before
                you see it.
              </li>
              <li>
                <span className="text-neutral-800 dark:text-neutral-200">It will refuse rather than guess.</span>{" "}
                Ask
                something the documents don&rsquo;t cover and it says so, even when the model knows the answer
                perfectly well. That&rsquo;s the whole point.
              </li>
              <li>
                <span className="text-neutral-800 dark:text-neutral-200">Questions are capped at 100 a day</span> across
                everyone using this demo.
              </li>
            </ul>
          </section>
        )}

        <ThreadView
          turns={thread.turns}
          pending={pending}
          askError={askError}
          starters={readOnly ? SAMPLE_STARTERS : OWN_STARTERS}
          canAsk={canAsk}
          onAsk={ask}
          onNewConversation={newConversation}
        />
        <div ref={endOfThread} />

        <footer className="text-xs text-neutral-400 dark:text-neutral-600">
          Next.js · FastAPI · LangGraph · Claude · Voyage embeddings · Postgres + pgvector ·{" "}
          <a
            href="https://github.com/Moe2111/rag-doc-qa-langgraph"
            target="_blank"
            rel="noreferrer"
            className="underline underline-offset-2 hover:text-neutral-600 dark:hover:text-neutral-400"
          >
            source
          </a>{" "}
          · rebuilt from{" "}
          <a
            href="https://github.com/Moe2111/rag-doc-qa"
            target="_blank"
            rel="noreferrer"
            className="underline underline-offset-2 hover:text-neutral-600 dark:hover:text-neutral-400"
          >
            v1
          </a>
        </footer>
      </main>

      <div className="fixed inset-x-0 bottom-0 bg-gradient-to-t from-stone-50 via-stone-50 to-transparent px-4 pb-6 pt-10 dark:from-neutral-950 dark:via-neutral-950 sm:px-6">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            ask(question);
          }}
          className="mx-auto flex w-full max-w-2xl gap-2"
        >
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            maxLength={MAX_QUESTION_CHARS}
            aria-label="Question"
            placeholder={
              !canAsk
                ? readOnly
                  ? "Loading the sample documents…"
                  : "Upload a document first…"
                : thread.threadId
                  ? "Ask a follow-up…"
                  : "Ask a question about the documents…"
            }
            className="flex-1 rounded-lg border border-neutral-300 bg-white px-3.5 py-2.5 text-[0.9375rem] text-neutral-900 shadow-sm outline-none transition-colors placeholder:text-neutral-400 focus:border-teal-600 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100 dark:placeholder:text-neutral-600 dark:focus:border-teal-500"
          />
          <button
            type="submit"
            disabled={pending !== null || !canAsk || question.trim() === ""}
            className="shrink-0 rounded-lg bg-teal-800 px-4 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-teal-700 disabled:cursor-not-allowed disabled:bg-neutral-300 disabled:text-neutral-500 dark:bg-teal-600 dark:hover:bg-teal-500 dark:disabled:bg-neutral-800 dark:disabled:text-neutral-600"
          >
            Ask
          </button>
        </form>
      </div>
    </div>
  );
}
