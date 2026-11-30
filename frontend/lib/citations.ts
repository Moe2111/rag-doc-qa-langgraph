import type { Citation } from "./api";

// The server's marker pattern (backend/src/docqa/answering/citations.py).
const MARKER = /\[(\d+)\]/g;

export type Segment = { kind: "text"; text: string } | { kind: "cite"; n: number; citation: Citation };

/**
 * Splits answer text at its [n] markers. Everything else stays plain text for React to render
 * as text, never HTML: answers are model output built from uploaded documents, so untrusted.
 * A marker with no matching citation stays literal text.
 */
export function splitMarkers(text: string, citations: readonly Citation[]): Segment[] {
  const byN = new Map(citations.map((c) => [c.n, c]));
  const segments: Segment[] = [];
  let last = 0;
  for (const match of text.matchAll(MARKER)) {
    const citation = byN.get(Number(match[1]));
    if (!citation) continue;
    if (match.index > last) segments.push({ kind: "text", text: text.slice(last, match.index) });
    segments.push({ kind: "cite", n: citation.n, citation });
    last = match.index + match[0].length;
  }
  if (last < text.length) segments.push({ kind: "text", text: text.slice(last) });
  return segments;
}
