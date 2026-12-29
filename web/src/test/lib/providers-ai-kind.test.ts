import { describe, expect, it } from "vitest";

import { aiKind } from "@/lib/providers";

const server = (url: string) => ({ "curator.provider": "openai_compatible", "curator.openai_base_url": url });

describe("aiKind", () => {
  it.each([
    [{}, "none"],
    [{ "curator.provider": "none" }, "none"],
    [{ "curator.provider": "anthropic" }, "key"],
    [{ "curator.provider": "openai" }, "key"],
    [{ "curator.provider": "google" }, "key"],
    [server("https://openrouter.ai/api/v1"), "openrouter"],
    [server("openrouter.ai/api/v1"), "openrouter"],
    [server("http://localhost:11434"), "server"],
    [server("http://notopenrouter.ai/v1"), "server"],
    [server(""), "server"],
  ])("reads %o as %s", (settings, kind) => {
    expect(aiKind(settings)).toBe(kind);
  });
});
