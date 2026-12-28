import { describe, expect, it } from "vitest";

import { hasUnsavedChanges, rowProblems, toInput } from "@/lib/rows/collections";
import type { PlexLibrary } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";

const LIBRARIES: PlexLibrary[] = [
  { key: "1", title: "Movies", type: "movie" },
  { key: "2", title: "4K Movies", type: "movie" },
  { key: "3", title: "TV Shows", type: "show" },
];

describe("hasUnsavedChanges", () => {
  it("reports a form matching the saved row as clean", () => {
    const row = fullCollection();
    expect(hasUnsavedChanges(toInput(row), row)).toBe(false);
  });

  it("reports an edited field as unsaved", () => {
    const row = fullCollection();
    expect(hasUnsavedChanges({ ...toInput(row), size: 25 }, row)).toBe(true);
  });

  it("compares nested objects and arrays by VALUE, not by identity or key order", () => {
    // The reason this is not `JSON.stringify`. The form rebuilds `poster` and `hub_anchor`
    // wholesale as you edit, so a stringify comparison reports a row as edited for having been
    // looked at — a warning about nothing, next to the Run button.
    const row = fullCollection({
      library_keys: ["1", "2"],
      hub_anchor: {
        "1": { anchor: "recentlyAdded", row: "", before: true, top: false, enabled: true },
      },
    });
    const saved = toInput(row);
    const reordered = {
      ...saved,
      library_keys: [...saved.library_keys],
      hub_anchor: {
        "1": { enabled: true, top: false, before: true, row: "", anchor: "recentlyAdded" },
      },
      poster: {
        style: saved.poster.style,
        title: saved.poster.title,
        subtitle: saved.poster.subtitle,
        mode: saved.poster.mode,
      },
    };
    expect(hasUnsavedChanges(reordered, row)).toBe(false);

    // ...but a genuinely different nested value is still caught.
    expect(
      hasUnsavedChanges(
        {
          ...reordered,
          hub_anchor: {
            "1": { top: true, before: true, anchor: "recentlyAdded" },
          },
        },
        row,
      ),
    ).toBe(true);
    expect(
      hasUnsavedChanges({ ...reordered, library_keys: ["2", "1"] }, row),
    ).toBe(true);
  });

  it("compares AI instructions as the server stores them: no text on the default, trimmed otherwise", () => {
    const onDefault = fullCollection({ ai_instructions: { mode: "default", text: "" } });
    // Text typed under Add and kept in the draft after switching back is never saved.
    expect(
      hasUnsavedChanges({ ...toInput(onDefault), ai_instructions: { mode: "default", text: "x" } }, onDefault),
    ).toBe(false);
    expect(
      hasUnsavedChanges({ ...toInput(onDefault), ai_instructions: { mode: "add", text: "x" } }, onDefault),
    ).toBe(true);

    const adding = fullCollection({ ai_instructions: { mode: "add", text: "x" } });
    expect(
      hasUnsavedChanges({ ...toInput(adding), ai_instructions: { mode: "add", text: "y" } }, adding),
    ).toBe(true);
    expect(
      hasUnsavedChanges({ ...toInput(adding), ai_instructions: { mode: "own", text: "x" } }, adding),
    ).toBe(true);
    expect(
      hasUnsavedChanges({ ...toInput(adding), ai_instructions: { mode: "add", text: " x " } }, adding),
    ).toBe(false);
  });

  it("treats a row being created as having nothing to differ from", () => {
    expect(hasUnsavedChanges(toInput(fullCollection()), null)).toBe(false);
  });
});

describe("toInput", () => {
  it("carries a row's AI instructions as just the mode and text the API accepts", () => {
    const saved = fullCollection({
      ai_instructions: { mode: "own", text: "Any decade.", extra: 1 },
    });
    expect(toInput(saved).ai_instructions).toEqual({ mode: "own", text: "Any decade." });
  });

  it("reads a row saved without AI instructions as using the default", () => {
    // A server from before the field sends none.
    const saved = fullCollection({ ai_instructions: undefined });

    expect(toInput(saved).ai_instructions).toEqual({ mode: "default", text: "" });
  });
});

describe("rowProblems", () => {
  it("says nothing about a healthy row, however much it sets for itself", () => {
    const own = fullCollection({ candidate_sources: ["trakt"], library_keys: ["2"], refresh_days: 3, min_rating: 7 });
    expect(rowProblems(own, LIBRARIES, { "trakt.client_id": "•••••" })).toEqual([]);
  });

  it("names a source whose key or provider isn't set up", () => {
    const row = fullCollection({ candidate_sources: ["trakt", "llm_web"] });
    expect(rowProblems(row, LIBRARIES, { "trakt.client_id": "•••••" })).toEqual(["Needs setup: AI web search"]);
    // Until settings load nothing is claimed either way.
    expect(rowProblems(row, LIBRARIES)).toEqual([]);
  });

  it("says when a library the row names has gone, once the libraries are known", () => {
    const row = fullCollection({ library_keys: ["9"] });
    expect(rowProblems(row, LIBRARIES)).toEqual(["A library it uses is gone from Plex"]);
    expect(rowProblems(row, null)).toEqual([]);
  });

  it("says when an AI row's AI is paused, and nothing of the sort for an ordinary row", () => {
    expect(rowProblems(fullCollection({ theme_id: 3, ai_paused: true }), LIBRARIES)).toEqual(["AI paused"]);
    expect(rowProblems(fullCollection({ theme_id: 3, ai_paused: false }), LIBRARIES)).toEqual([]);
    expect(rowProblems(fullCollection({ ai_paused: true }), LIBRARIES)).toEqual([]);
  });

  it.each([
    [{ placement: "off", placement_friends: "off" }, ["Not on any Home screen or shelf"]],
    [{ placement: "both", placement_friends: "off" }, ["Not shown on other people’s screens"]],
    [{ placement: "off", placement_friends: "both" }, []],
  ] as const)("says who a placement of %o leaves the row off for", (patch, problems) => {
    expect(rowProblems(fullCollection(patch), LIBRARIES)).toEqual(problems);
  });
});

describe("an AI row with no AI provider", () => {
  const line = "Needs an AI provider (add one in Connections)";

  it.each(["agent", "explore"] as const)("says so for the %s mode, and only while there is none", (theme_mode) => {
    const row = fullCollection({ theme_mode });
    expect(rowProblems(row, LIBRARIES, { "curator.provider": "none" })).toContain(line);
    expect(rowProblems(row, LIBRARIES, { "curator.provider": "anthropic" })).not.toContain(line);
    expect(rowProblems(row, LIBRARIES)).not.toContain(line);
  });

  it.each([
    [{ theme_mode: "agent", agent_scope: "everyone" }, false],
    [{ theme_mode: "agent", agent_scope: "person" }, true],
    [{ theme_mode: "explore", agent_scope: "everyone" }, true],
  ] as const)("with only a ChatGPT plan, %o needs a provider: %s", (patch, needed) => {
    const plan = { plan_ready: true, plan_scheduled: true };
    const problems = rowProblems(fullCollection(patch), LIBRARIES, { "curator.provider": "none" }, plan);
    expect(problems.includes(line)).toBe(needed);
  });

  it("asks for the OK a ChatGPT plan needs to run on a schedule", () => {
    const row = fullCollection({ theme_mode: "agent", agent_scope: "everyone" });
    const plan = { plan_ready: true, plan_scheduled: false };
    const ask = "Can’t use your ChatGPT plan on a schedule yet (allow it in Connections)";
    expect(rowProblems(row, LIBRARIES, { "curator.provider": "none" }, plan)).toContain(ask);
    // With a provider set up, a schedule falls to its API key.
    expect(rowProblems(row, LIBRARIES, { "curator.provider": "anthropic" }, plan)).not.toContain(ask);
  });

  it("says nothing of a saved theme, which builds without one", () => {
    const row = fullCollection({ theme_id: 3, theme_mode: "fixed" });
    expect(rowProblems(row, LIBRARIES, { "curator.provider": "none" })).not.toContain(line);
  });
});
