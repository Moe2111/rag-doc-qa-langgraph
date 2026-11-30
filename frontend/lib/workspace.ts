// The workspace is a UUID4 the browser makes and keeps (ADR-0007): a capability link, not an
// account. Whoever holds the ID can read and change that workspace.

const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function isWorkspaceId(value: string): boolean {
  return UUID4.test(value);
}

type RandomSource = Pick<Crypto, "getRandomValues"> & { randomUUID?: () => string };

/** A new UUID4, lowercase. randomUUID needs a secure context, so fall back to random bytes. */
export function newWorkspaceId(random: RandomSource = globalThis.crypto): string {
  if (typeof random.randomUUID === "function") {
    try {
      return random.randomUUID().toLowerCase();
    } catch {
      // Not a secure context (e.g. a LAN address over http).
    }
  }
  const bytes = random.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

const SAMPLE_ENV = (process.env.NEXT_PUBLIC_DOCQA_SAMPLE_WORKSPACE ?? "").trim().toLowerCase();

/** The read-only sample workspace, or null when this build has none. */
export const SAMPLE_WORKSPACE: string | null = isWorkspaceId(SAMPLE_ENV) ? SAMPLE_ENV : null;

export type View = "sample" | "own";

export interface Prefs {
  ownWorkspace: string;
  view: View;
}

const KEYS = { workspace: "docqa.workspace_id", view: "docqa.view" } as const;

// Read once per page load, then owned by this tab. Storage only persists the values for the next
// visit; tabs don't follow each other's switches, since a switch mid-conversation in another tab
// would move this tab's thread to the wrong workspace.
let prefs: Prefs | null = null;
const listeners = new Set<() => void>();

/** localStorage, or null when the browser blocks or fails it. Never throws. */
function read(key: string): string | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Blocked or full: the value lasts for this page load only.
  }
}

function load(): Prefs {
  let ownWorkspace = (read(KEYS.workspace) ?? "").toLowerCase();
  if (!isWorkspaceId(ownWorkspace)) {
    ownWorkspace = newWorkspaceId();
    write(KEYS.workspace, ownWorkspace);
  }
  const view: View = !SAMPLE_WORKSPACE ? "own" : read(KEYS.view) === "own" ? "own" : "sample";
  return { ownWorkspace, view };
}

/** For useSyncExternalStore: a stable object until this tab changes it. */
export function getPrefs(): Prefs {
  prefs ??= load();
  return prefs;
}

export function subscribePrefs(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

export function setView(view: View): void {
  prefs = { ...getPrefs(), view };
  write(KEYS.view, view);
  listeners.forEach((l) => l());
}
