import type { Answer } from "@/lib/api";
import { splitMarkers } from "@/lib/citations";

// The API cuts snippets at 200 code points; a passage of exactly 200 also gets the ellipsis.
const SNIPPET_CHARS = 200;

/**
 * One answer: text with [n] links to its numbered citations, or the refusal. Answers come from
 * a model reading uploaded documents, so everything here is rendered as text, never as HTML.
 */
export function AnswerView({ answer, turn }: { answer: Answer; turn: number }) {
  if (answer.refused) {
    return (
      <div className="rounded-lg border border-amber-300 bg-amber-50/70 px-4 py-3 dark:border-amber-800/70 dark:bg-amber-950/30">
        <span className="text-[0.6875rem] font-medium uppercase tracking-wider text-amber-800 dark:text-amber-400">
          Not in the documents
        </span>
        <p className="mt-1 whitespace-pre-wrap text-[0.9375rem] leading-7 text-neutral-700 dark:text-neutral-300">
          {answer.text}
        </p>
      </div>
    );
  }

  const anchor = (n: number) => `c-${turn}-${n}`;

  return (
    <div className="border-l-2 border-neutral-200 pl-4 dark:border-neutral-800">
      <p className="whitespace-pre-wrap text-[0.9375rem] leading-7 text-neutral-700 dark:text-neutral-300">
        {splitMarkers(answer.text, answer.citations).map((segment, i) =>
          segment.kind === "text" ? (
            segment.text
          ) : (
            <sup key={i}>
              <a
                href={`#${anchor(segment.n)}`}
                aria-label={`Citation ${segment.n}`}
                className="px-0.5 font-medium text-teal-800 no-underline hover:underline dark:text-teal-400"
              >
                [{segment.n}]
              </a>
            </sup>
          ),
        )}
      </p>

      {answer.citations.length > 0 && (
        <ol className="mt-4 flex flex-col gap-2">
          {answer.citations.map((c) => (
            <li
              key={c.n}
              id={anchor(c.n)}
              className="scroll-mt-24 rounded-lg bg-teal-50/60 px-3 py-2 ring-1 ring-inset ring-teal-600/15 target:ring-teal-600/50 dark:bg-teal-950/30 dark:ring-teal-400/20 dark:target:ring-teal-400/60"
            >
              <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
                <span className="font-semibold tabular-nums text-teal-900 dark:text-teal-300">[{c.n}]</span>
                <span className="font-medium text-teal-900 dark:text-teal-300">{c.name}</span>
                {c.page !== null && (
                  <span className="tabular-nums text-neutral-500 dark:text-neutral-400">p. {c.page}</span>
                )}
              </div>
              <p className="mt-1 text-[0.8125rem] leading-5 text-neutral-600 dark:text-neutral-400">
                {c.snippet}
                {[...c.snippet].length >= SNIPPET_CHARS ? "…" : ""}
              </p>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
