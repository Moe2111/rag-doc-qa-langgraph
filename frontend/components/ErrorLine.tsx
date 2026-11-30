export interface ShownError {
  message: string;
  requestId: string | null;
}

/** A failure as text, with the request ID when it helps find the server's log line. */
export function ErrorLine({ error }: { error: ShownError | null }) {
  if (!error) return null;
  return (
    <p role="alert" className="text-sm text-red-700 dark:text-red-400">
      {error.message}
      {error.requestId && (
        <span className="ml-2 font-mono text-[0.6875rem] text-neutral-500 dark:text-neutral-500">
          request {error.requestId}
        </span>
      )}
    </p>
  );
}
