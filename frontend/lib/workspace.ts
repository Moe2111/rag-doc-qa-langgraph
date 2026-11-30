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

let cached: Prefs | null = null;
let memoryOnly: Prefs | null = null; // when localStorage is unavailable
const listeners = new Set<() => void>();

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // blocked by the browser's privacy settings
  }
}

function load(): Prefs {
  const store = storage();
  if (!store) {
    memoryOnly ??= { ownWorkspace: newWorkspaceId(), view: SAMPLE_WORKSPACE ? "sample" : "own" };
    return memoryOnly;
  }
  let ownWorkspace = (store.getItem(KEYS.workspace) ?? "").toLowerCase();
  if (!isWorkspaceId(ownWorkspace)) {
    ownWorkspace = newWorkspaceId();
    store.setItem(KEYS.workspace, ownWorkspace);
  }
  const saved = store.getItem(KEYS.view);
  const view: View = !SAMPLE_WORKSPACE ? "own" : saved === "own" ? "own" : "sample";
  return { ownWorkspace, view };
}

/** For useSyncExternalStore: a stable object until something changes. */
export function getPrefs(): Prefs {
  cached ??= load();
  return cached;
}

export function subscribePrefs(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (e: StorageEvent) => {
    if (e.key === KEYS.workspace || e.key === KEYS.view) {
      cached = null;
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function setView(view: View): void {
  const store = storage();
  if (store) store.setItem(KEYS.view, view);
  else if (memoryOnly) memoryOnly = { ...memoryOnly, view };
  cached = null;
  listeners.forEach((l) => l());
}
