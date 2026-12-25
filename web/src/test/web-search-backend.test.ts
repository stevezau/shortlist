import { describe, expect, it } from "vitest";

import {
  SOURCES,
  aiInstructionsInert,
  hasKeenable,
  hasSearxng,
  hasWebSearch,
  sourceBlockedReason,
} from "@/lib/sources";
import type { Settings } from "@/lib/types";

/** Settings carrying only what a case is about — everything else stays unset. */
function settings(values: Record<string, string>): Settings {
  return values as unknown as Settings;
}

const LLM_WEB = SOURCES.find((s) => s.id === "llm_web")!;
const CLAUDE = { "curator.provider": "anthropic" }; // can search natively
const OLLAMA = { "curator.provider": "openai_compatible" }; // cannot
const SEARX = { "searxng.url": "http://searx.local:8080" };
const EXA = { "exa.apikey": "key" };

describe("hasSearxng", () => {
  it("is true only once an address is on file", () => {
    expect(hasSearxng(settings({}))).toBe(false);
    expect(hasSearxng(settings(SEARX))).toBe(true);
  });
});

describe("hasWebSearch across the backend × configuration matrix", () => {
  it("lets a local model search once SearXNG is configured", () => {
    // The whole point of issue #78: Ollama has no native search, and this is the local way to give
    // it one — no paid vendor anywhere in the path.
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" }),
      ),
    ).toBe(true);
  });

  it("blocks the searxng backend until an address is entered", () => {
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, "llm_web.search_provider": "searxng" }),
      ),
    ).toBe(false);
  });

  it("does not let an Exa key satisfy the searxng backend", () => {
    // Explicit means explicit — the UI must not report "ready" via a backend the owner didn't pick.
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, ...EXA, "llm_web.search_provider": "searxng" }),
      ),
    ).toBe(false);
  });

  it("does not let a SearXNG address satisfy the exa backend", () => {
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "exa" }),
      ),
    ).toBe(false);
  });

  it("is satisfied by the chosen backend alone", () => {
    // `auto` (which accepted either) was removed in 1.3 — a backend is now always named.
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" }),
      ),
    ).toBe(true);
    expect(
      hasWebSearch(
        settings({ ...OLLAMA, ...EXA, "llm_web.search_provider": "exa" }),
      ),
    ).toBe(true);
    expect(hasWebSearch(settings(OLLAMA))).toBe(false);
  });

  it("requires an AI provider for SearXNG, which only returns snippets", () => {
    // Named for SearXNG on purpose: this used to claim "whatever the backend", which stopped being
    // true when Exa began extracting titles itself.
    expect(
      hasWebSearch(
        settings({ ...SEARX, "llm_web.search_provider": "searxng" }),
      ),
    ).toBe(false);
  });

  it("requires NO AI provider for Exa, which extracts titles itself", () => {
    // The cell this matrix existed to pin and did not cover.
    expect(
      hasWebSearch(
        settings({
          "exa.apikey": "•••••",
          "llm_web.search_provider": "exa",
          "curator.provider": "none",
        }),
      ),
    ).toBe(true);
  });

  it("is satisfied by a native-capable provider on the default backend", () => {
    expect(hasWebSearch(settings(CLAUDE))).toBe(true);
  });
});

describe("sourceBlockedReason names the fix for the chosen backend", () => {
  it("points at the SearXNG address when that backend is chosen but unset", () => {
    const reason = sourceBlockedReason(
      LLM_WEB,
      settings({ ...OLLAMA, "llm_web.search_provider": "searxng" }),
    );
    expect(reason).toMatch(/SearXNG/);
  });

  it("mentions SearXNG as an option for a provider that cannot search itself", () => {
    // Before #78 this sentence offered Exa as the only way out for Ollama, which is exactly the
    // dead end a fully self-hosted owner hit.
    const reason = sourceBlockedReason(
      LLM_WEB,
      settings({ ...OLLAMA, "llm_web.search_provider": "native" }),
    );
    expect(reason).toMatch(/SearXNG/);
  });

  it.each([
    [
      "native, no provider",
      {},
      "Needs Claude, GPT or Gemini (add one in Connections), or switch the search backend to Exa.",
    ],
    [
      "native, Ollama",
      OLLAMA,
      "Your AI provider can't search the web by itself. Change it to Claude, GPT or Gemini in Connections, or switch the search backend to Exa, Keenable or SearXNG.",
    ],
    [
      "native, OpenAI-compatible",
      { "curator.provider": "openai_compatible" },
      "Your AI provider can't search the web by itself. Change it to Claude, GPT or Gemini in Connections, or switch the search backend to Exa, Keenable or SearXNG.",
    ],
    ["Exa, no key", { "llm_web.search_provider": "exa" }, "Needs an Exa API key (Connections), or switch the search backend."],
  ] as const)("%s", (_label, values, expected) => {
    expect(sourceBlockedReason(LLM_WEB, settings(values as Record<string, string>))).toBe(expected);
  });

  it("asks for the Trakt key", () => {
    const trakt = SOURCES.find((source) => source.requires === "trakt")!;

    expect(sourceBlockedReason(trakt, settings({}))).toBe("Needs a Trakt API key (add it in Connections).");
  });

  it("is null once the source can actually run", () => {
    expect(
      sourceBlockedReason(
        LLM_WEB,
        settings({ ...OLLAMA, ...SEARX, "llm_web.search_provider": "searxng" }),
      ),
    ).toBeNull();
  });
});

describe("aiInstructionsInert: whether anything reads a row's AI instructions", () => {
  // Mirrors `inert` in the server's prompt preview (`api/ai.py`); test_api_ai.py holds the same matrix.
  it.each([
    ["no provider", {}, "no_provider"],
    ["provider none", { "curator.provider": "none" }, "no_provider"],
    ["Exa, no provider", { "curator.provider": "none", "llm_web.search_provider": "exa" }, "no_provider"],
    ["SearXNG, no provider", { "curator.provider": "none", "llm_web.search_provider": "searxng" }, "no_provider"],
    ["native, Claude", CLAUDE, null],
    ["native, GPT", { "curator.provider": "openai" }, null],
    ["native, Gemini", { "curator.provider": "google" }, null],
    ["native, Ollama", OLLAMA, "no_native_search"],
    ["native, OpenAI-compatible", { "curator.provider": "openai_compatible" }, "no_native_search"],
    ["a stored 'auto' (native), Ollama", { ...OLLAMA, "llm_web.search_provider": "auto" }, "no_native_search"],
    ["Exa, Ollama", { ...OLLAMA, "llm_web.search_provider": "exa" }, null],
    ["SearXNG, Ollama", { ...OLLAMA, "llm_web.search_provider": "searxng" }, null],
  ] as const)("%s → %s", (_label, values, expected) => {
    expect(aiInstructionsInert(settings(values as Record<string, string>))).toBe(expected);
  });
});

describe("Keenable as the chosen backend", () => {
  const KEENABLE = { "llm_web.search_provider": "keenable" };

  it("is ready once chosen, with no key, because it searches keyless", () => {
    expect(hasKeenable(settings({}))).toBe(false);
    expect(hasKeenable(settings({ "keenable.apikey": "•••••" }))).toBe(false); // a key alone selects nothing
    expect(hasKeenable(settings(KEENABLE))).toBe(true);
  });

  it("requires an AI provider, because Keenable only returns snippets", () => {
    expect(hasWebSearch(settings({ ...KEENABLE, ...CLAUDE }))).toBe(true);
    expect(hasWebSearch(settings({ ...KEENABLE, ...OLLAMA }))).toBe(true);
    expect(hasWebSearch(settings(KEENABLE))).toBe(false);
  });

  it("does not let another backend's setup satisfy it, or the reverse", () => {
    expect(hasWebSearch(settings({ ...OLLAMA, ...EXA, ...SEARX }))).toBe(false);
    expect(
      hasWebSearch(settings({ ...OLLAMA, ...EXA, "llm_web.search_provider": "keenable" })),
    ).toBe(true);
  });

  it("names the missing AI provider when Keenable has no model to read its results", () => {
    expect(sourceBlockedReason(LLM_WEB, settings(KEENABLE))).toMatch(/AI provider to read Keenable/);
  });

  it("is a backend the AI instructions do act on once a provider exists", () => {
    expect(aiInstructionsInert(settings({ ...KEENABLE, ...OLLAMA }))).toBeNull();
    expect(aiInstructionsInert(settings(KEENABLE))).toBe("no_provider");
  });
});
