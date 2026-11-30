import { describe, expect, it } from "vitest";

import type { Citation } from "./api";
import { splitMarkers } from "./citations";

const cite = (n: number): Citation => ({ n, document_id: "d", name: "a.pdf", page: n, snippet: "s" });

describe("splitMarkers", () => {
  it("splits text around markers in order", () => {
    expect(splitMarkers("Storms [1] and tides [2].", [cite(1), cite(2)])).toEqual([
      { kind: "text", text: "Storms " },
      { kind: "cite", n: 1, citation: cite(1) },
      { kind: "text", text: " and tides " },
      { kind: "cite", n: 2, citation: cite(2) },
      { kind: "text", text: "." },
    ]);
  });

  it("handles adjacent and multi-digit markers", () => {
    const segments = splitMarkers("A [1][12]", [cite(1), cite(12)]);

    expect(segments.map((s) => (s.kind === "cite" ? s.n : s.text))).toEqual(["A ", 1, 12]);
  });

  it("leaves a marker with no citation as literal text", () => {
    expect(splitMarkers("See [7] here [1]", [cite(1)])).toEqual([
      { kind: "text", text: "See [7] here " },
      { kind: "cite", n: 1, citation: cite(1) },
    ]);
  });

  it("keeps markup as one plain text segment, verbatim", () => {
    const text = '<img src=x onerror="alert(1)"> <b>bold</b>';

    expect(splitMarkers(text, [cite(1)])).toEqual([{ kind: "text", text }]);
  });

  it("returns nothing for empty text and one segment for text without markers", () => {
    expect(splitMarkers("", [])).toEqual([]);
    expect(splitMarkers("plain", [])).toEqual([{ kind: "text", text: "plain" }]);
  });
});
