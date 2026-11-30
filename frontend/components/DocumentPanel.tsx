"use client";

import { useEffect, useRef, useState } from "react";

import type { DocumentId, DocumentInfo } from "@/lib/api";
import { Dots } from "./Dots";
import { ErrorLine, type ShownError } from "./ErrorLine";

/** The workspace's documents: upload (own workspace only), filter what a question searches, delete. */
export function DocumentPanel({
  readOnly,
  documents,
  loadError,
  selected,
  uploading,
  uploadError,
  removing,
  onUpload,
  onToggle,
  onRemove,
  onRetry,
}: {
  readOnly: boolean;
  documents: DocumentInfo[] | null; // null while loading
  loadError: ShownError | null;
  selected: DocumentId[];
  uploading: boolean;
  uploadError: ShownError | null;
  removing: ReadonlySet<DocumentId>;
  onUpload: (file: File) => void;
  onToggle: (documentId: DocumentId) => void;
  onRemove: (document: DocumentInfo) => void;
  onRetry: () => void;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  // A file dropped anywhere else (or on the zone mid-upload) would open in the tab and lose the page.
  useEffect(() => {
    const block = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
    };
    window.addEventListener("dragover", block);
    window.addEventListener("drop", block);
    return () => {
      window.removeEventListener("dragover", block);
      window.removeEventListener("drop", block);
    };
  }, []);

  function take(file: File | undefined) {
    if (file && !uploading) onUpload(file);
    if (fileInput.current) fileInput.current.value = "";
  }

  const count = documents?.length ?? 0;

  return (
    <section className="flex flex-col gap-3">
      {!readOnly && (
        <label
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            take(e.dataTransfer.files?.[0]);
          }}
          className={`group flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed px-6 py-8 text-center transition-colors ${
            dragging
              ? "border-teal-600 bg-teal-50/60 dark:border-teal-500 dark:bg-teal-950/30"
              : "border-neutral-300 bg-white hover:border-neutral-400 dark:border-neutral-800 dark:bg-neutral-900/40 dark:hover:border-neutral-700"
          } ${uploading ? "cursor-progress opacity-60" : ""}`}
        >
          <input
            ref={fileInput}
            type="file"
            accept=".pdf,.txt,.md"
            disabled={uploading}
            onChange={(e) => take(e.target.files?.[0])}
            className="sr-only"
          />
          {uploading ? (
            <>
              <Dots />
              <span className="text-sm text-neutral-600 dark:text-neutral-400">Extracting, splitting and indexing…</span>
              <span className="text-xs text-neutral-500 dark:text-neutral-500">
                A few seconds for a short file, longer for a large PDF
              </span>
            </>
          ) : (
            <>
              <span className="text-sm font-medium text-neutral-800 dark:text-neutral-200">
                Drop a file here, or click to browse
              </span>
              <span className="text-xs text-neutral-500 dark:text-neutral-500">
                PDF, TXT or MD up to 10 MB · text-based files only (scanned pages won&rsquo;t work)
              </span>
            </>
          )}
        </label>
      )}

      <ErrorLine error={uploadError} />
      {loadError && (
        <div className="flex flex-wrap items-center gap-3">
          <ErrorLine error={loadError} />
          <button
            onClick={onRetry}
            className="rounded-md border border-neutral-300 px-2.5 py-1 text-xs text-neutral-700 hover:border-teal-600 hover:text-teal-900 dark:border-neutral-700 dark:text-neutral-300 dark:hover:border-teal-500 dark:hover:text-teal-300"
          >
            Retry
          </button>
        </div>
      )}

      {documents === null && !loadError && (
        <div className="flex items-center gap-2.5" aria-live="polite">
          <Dots />
          <span className="text-sm text-neutral-500 dark:text-neutral-400">Loading documents…</span>
        </div>
      )}

      {documents !== null && count === 0 && readOnly && (
        <p className="text-sm text-neutral-500 dark:text-neutral-400">The sample workspace is empty.</p>
      )}

      {count > 0 && (
        <div className="flex flex-col gap-2">
          <ul className="flex flex-col gap-1.5">
            {documents!.map((doc) => (
              <li
                key={doc.document_id}
                className="flex items-center gap-2.5 rounded-lg border border-neutral-200 bg-white py-1.5 pl-3 pr-2 text-sm dark:border-neutral-800 dark:bg-neutral-900"
              >
                <input
                  type="checkbox"
                  checked={selected.includes(doc.document_id)}
                  onChange={() => onToggle(doc.document_id)}
                  aria-label={`Search ${doc.name}`}
                  className="h-3.5 w-3.5 shrink-0 accent-teal-700 dark:accent-teal-500"
                />
                <span className="min-w-0 flex-1 truncate text-neutral-800 dark:text-neutral-200" title={doc.name}>
                  {doc.name}
                </span>
                <span className="rounded bg-neutral-100 px-1.5 py-0.5 text-[0.6875rem] tabular-nums text-neutral-600 dark:bg-neutral-800 dark:text-neutral-400">
                  {doc.pages} {doc.pages === 1 ? "page" : "pages"}
                </span>
                {!readOnly && (
                  <button
                    onClick={() => onRemove(doc)}
                    disabled={removing.has(doc.document_id)}
                    aria-label={`Delete ${doc.name}`}
                    className="rounded px-1.5 py-0.5 text-xs text-neutral-500 transition-colors hover:bg-red-50 hover:text-red-700 disabled:opacity-50 dark:text-neutral-500 dark:hover:bg-red-950/40 dark:hover:text-red-400"
                  >
                    {removing.has(doc.document_id) ? "Deleting…" : "Delete"}
                  </button>
                )}
              </li>
            ))}
          </ul>
          <p className="text-[0.8125rem] leading-5 text-neutral-500 dark:text-neutral-500" aria-live="polite">
            {selected.length === 0
              ? `Searching all ${count} ${count === 1 ? "document" : "documents"}. Tick some to search only those.`
              : `Searching ${selected.length} of ${count} documents.`}
          </p>
        </div>
      )}
    </section>
  );
}
