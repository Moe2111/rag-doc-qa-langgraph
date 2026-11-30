import { describe, expect, it } from "vitest";

import { isWorkspaceId, newWorkspaceId } from "./workspace";

describe("workspace IDs", () => {
  it("makes lowercase UUID4s the API accepts", () => {
    const id = newWorkspaceId();

    expect(isWorkspaceId(id)).toBe(true);
    expect(id).toBe(id.toLowerCase());
  });

  it("falls back to random bytes when randomUUID is unavailable", () => {
    const random = { getRandomValues: crypto.getRandomValues.bind(crypto) };

    for (let i = 0; i < 50; i++) expect(isWorkspaceId(newWorkspaceId(random))).toBe(true);
  });

  it("falls back when randomUUID throws outside a secure context", () => {
    const random = {
      randomUUID: (): string => {
        throw new TypeError("insecure context");
      },
      getRandomValues: crypto.getRandomValues.bind(crypto),
    };

    expect(isWorkspaceId(newWorkspaceId(random))).toBe(true);
  });

  it("rejects other UUID versions and junk", () => {
    expect(isWorkspaceId("dede8255-fc68-4aea-a810-0790fd93840a")).toBe(true);
    expect(isWorkspaceId("6ba7b810-9dad-11d1-80b4-00c04fd430c8")).toBe(false); // v1
    expect(isWorkspaceId("not-a-uuid")).toBe(false);
    expect(isWorkspaceId("")).toBe(false);
  });
});
