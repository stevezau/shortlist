import { describe, expect, it } from "vitest";

import { devProxy } from "../../dev-proxy";

/** Vite forwards a request whose path starts with one of the proxy keys, and serves the app otherwise. */
const isForwarded = (path: string) =>
  Object.keys(devProxy("http://backend")).some((prefix) => path.startsWith(prefix));

describe("the dev server's proxy", () => {
  it.each([
    "/api/settings",
    "/assistant/grants",
    "/assistant/grants/abc/revoke",
    "/assistant/oauth/authorize",
    "/assistant/oauth/consent",
  ])("forwards %s to the backend", (path) => {
    expect(isForwarded(path)).toBe(true);
  });

  it.each(["/assistant/consent", "/assistant/changes/abc"])("leaves the app's own page %s alone", (path) => {
    expect(isForwarded(path)).toBe(false);
  });
});
