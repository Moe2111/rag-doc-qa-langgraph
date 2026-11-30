import type { View } from "@/lib/workspace";

const TABS: { view: View; label: string }[] = [
  { view: "sample", label: "Sample documents" },
  { view: "own", label: "My documents" },
];

/** Sample (read-only, shared) or this browser's own workspace. */
export function WorkspaceSwitch({
  view,
  ownWorkspace,
  onChange,
}: {
  view: View;
  ownWorkspace: string;
  onChange: (view: View) => void;
}) {
  return (
    <div className="flex flex-col gap-2">
      <div role="tablist" aria-label="Workspace" className="flex gap-1 self-start rounded-lg bg-neutral-200/70 p-1 dark:bg-neutral-800/70">
        {TABS.map((tab) => (
          <button
            key={tab.view}
            role="tab"
            aria-selected={view === tab.view}
            onClick={() => view !== tab.view && onChange(tab.view)}
            className={`rounded-md px-3 py-1.5 text-[0.8125rem] font-medium transition-colors ${
              view === tab.view
                ? "bg-white text-neutral-900 shadow-sm dark:bg-neutral-900 dark:text-neutral-100"
                : "text-neutral-600 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-neutral-200"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <p className="text-xs leading-5 text-neutral-500 dark:text-neutral-500">
        {view === "sample" ? (
          <>NIST CSF 2.0, NIST AI RMF 1.0 and the OWASP Top 10 for LLM Applications 2025. Read-only.</>
        ) : (
          <>
            Your workspace <span className="font-mono">{ownWorkspace.slice(0, 8)}…</span> lives in this browser. Anyone
            with its ID could read it, so don&rsquo;t upload anything private.
          </>
        )}
      </p>
    </div>
  );
}
