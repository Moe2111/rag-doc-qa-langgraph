import type { Answer } from "@/lib/api";
import { AnswerView } from "./AnswerView";
import { Dots } from "./Dots";
import { ErrorLine, type ShownError } from "./ErrorLine";

export interface Turn {
  question: string;
  answer: Answer;
  /** The previous conversation had expired, so this answer started a new one. */
  restarted: boolean;
}

/** Starter questions, then the conversation so far, the pending question and any error. */
export function ThreadView({
  turns,
  pending,
  askError,
  starters,
  canAsk,
  onAsk,
  onNewConversation,
}: {
  turns: Turn[];
  pending: string | null;
  askError: ShownError | null;
  starters: string[];
  canAsk: boolean;
  onAsk: (question: string) => void;
  onNewConversation: () => void;
}) {
  const started = turns.length > 0 || pending !== null;

  return (
    <section className="flex flex-col gap-8">
      {!started && canAsk && (
        <div className="flex flex-col gap-2.5">
          <span className="text-[0.6875rem] uppercase tracking-wider text-neutral-400 dark:text-neutral-600">
            Try asking
          </span>
          <div className="flex flex-wrap gap-2">
            {starters.map((s) => (
              <button
                key={s}
                onClick={() => onAsk(s)}
                className="rounded-lg border border-neutral-200 bg-white px-3 py-1.5 text-left text-[0.8125rem] text-neutral-700 transition-colors hover:border-teal-600 hover:text-teal-900 dark:border-neutral-800 dark:bg-neutral-900 dark:text-neutral-300 dark:hover:border-teal-500 dark:hover:text-teal-300"
              >
                {s}
              </button>
            ))}
          </div>
        </div>
      )}

      {turns.map((turn, i) => (
        <article key={i} className="flex flex-col gap-3.5">
          {turn.restarted && (
            <p className="text-xs text-neutral-500 dark:text-neutral-500">
              The earlier conversation had expired, so this question started a new one.
            </p>
          )}
          <h2 className="text-[0.9375rem] font-semibold leading-6 text-neutral-900 dark:text-neutral-100">
            {turn.question}
          </h2>
          <AnswerView answer={turn.answer} turn={i} />
        </article>
      ))}

      {pending !== null && (
        <div className="flex flex-col gap-3.5">
          <h2 className="text-[0.9375rem] font-semibold leading-6 text-neutral-900 dark:text-neutral-100">{pending}</h2>
          <div className="flex items-center gap-2.5" aria-live="polite">
            <Dots />
            <span className="text-sm text-neutral-500 dark:text-neutral-400">Searching the documents…</span>
          </div>
        </div>
      )}

      <ErrorLine error={askError} />

      {turns.length > 0 && pending === null && (
        <button
          onClick={onNewConversation}
          className="self-start text-xs text-neutral-500 underline underline-offset-2 hover:text-neutral-800 dark:text-neutral-500 dark:hover:text-neutral-300"
        >
          New conversation
        </button>
      )}
    </section>
  );
}
