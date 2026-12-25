import { describe, expect, it } from "vitest";

import { blankInput, hasUnsavedChanges, rowOverrides, toInput } from "@/lib/collections";
import type { Collection, CollectionInput, PlexLibrary } from "@/lib/types";
import { fullCollection } from "@/test/collection-builders";

const LIBRARIES: PlexLibrary[] = [
  { key: "1", title: "Movies", type: "movie" },
  { key: "2", title: "4K Movies", type: "movie" },
  { key: "3", title: "TV Shows", type: "show" },
];

function collection(patch: Partial<Collection> = {}): Collection {
  return {
    id: 1,
    slug: "hidden-gems",
    name: "Hidden Gems",
    last_run_id: null,
    build: "per_person",
    audience: "everyone",
    audience_user_ids: [],
    enabled: true,
    size: 15,
    media: "both",
    sort_order: 0,
    name_template: "",
    min_watchers: 2,
    request_tag: "",
    candidate_sources: [],
    library_keys: [],
    watched_pct: null,
    refresh_days: null,
    placement: "both",
    placement_friends: "both",
    pin_top: false,
    hub_anchor: {},
    req_auto_user_tag: null,
    ...patch,
  } as Collection;
}

describe("hasUnsavedChanges", () => {
  it("reports a form matching the saved row as clean", () => {
    const row = collection();
    expect(hasUnsavedChanges(toInput(row), row)).toBe(false);
  });

  it("reports an edited field as unsaved", () => {
    const row = collection();
    expect(hasUnsavedChanges({ ...toInput(row), size: 25 }, row)).toBe(true);
  });

  it("compares nested objects and arrays by VALUE, not by identity or key order", () => {
    // The reason this is not `JSON.stringify`. The form rebuilds `poster` and `hub_anchor`
    // wholesale as you edit, so a stringify comparison reports a row as edited for having been
    // looked at — a warning about nothing, next to the Run button.
    const row = collection({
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
    const onDefault = collection({ ai_instructions: { mode: "default", text: "" } });
    // Text typed under Add and kept in the draft after switching back is never saved.
    expect(
      hasUnsavedChanges({ ...toInput(onDefault), ai_instructions: { mode: "default", text: "x" } }, onDefault),
    ).toBe(false);
    expect(
      hasUnsavedChanges({ ...toInput(onDefault), ai_instructions: { mode: "add", text: "x" } }, onDefault),
    ).toBe(true);

    const adding = collection({ ai_instructions: { mode: "add", text: "x" } });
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
    expect(hasUnsavedChanges(toInput(collection()), null)).toBe(false);
  });
});

describe("toInput", () => {
  it("carries a row's AI instructions as just the mode and text the API accepts", () => {
    const saved = collection({
      ai_instructions: { mode: "own", text: "Any decade.", extra: 1 },
    });
    expect(toInput(saved).ai_instructions).toEqual({ mode: "own", text: "Any decade." });
  });

  it("reads a row saved without AI instructions as using the default", () => {
    expect(toInput(collection()).ai_instructions).toEqual({ mode: "default", text: "" });
  });
});

describe("rowOverrides", () => {
  it("returns nothing for a row that is entirely on the global defaults", () => {
    expect(rowOverrides(collection(), LIBRARIES)).toEqual([]);
  });

  it.each([
    ["a row that skips people with no history", { cold_start: "skip" }, ["Skipped without watch history"]],
    ["a row that fills in for them", { cold_start: "popular" }, []],
    ["a row that follows the global cold start", { cold_start: null }, []],
    ["a row that cycles watches", { seed_window: 3 }, ["Cycles 3 recent watches"]],
    ["a row on the latest watch only", { seed_window: 1 }, []],
    [
      "a row placed after another on the shelf",
      { hub_anchor: { "1": { anchor: "Recently Added", row: "", before: false, top: false, enabled: true } } },
      ["Custom shelf position"],
    ],
  ] as const)("badges %s", (_, patch, badges) => {
    expect(rowOverrides(collection(patch as Partial<Collection>), LIBRARIES)).toEqual(badges);
  });

  it("names the row's own sources by their short labels", () => {
    const parts = rowOverrides(
      collection({ candidate_sources: ["trakt", "llm_web"] }),
      LIBRARIES,
    );
    expect(parts).toContain("Sources: Trakt, AI web search");
  });

  it("badges a source whose global dependency isn't met as 'Needs setup', not as active", () => {
    // With settings known: Trakt has a key (runnable), AI web search has neither curator nor Exa key.
    const parts = rowOverrides(
      collection({ candidate_sources: ["trakt", "llm_web"] }),
      LIBRARIES,
      { "trakt.client_id": "•••••" },
    );
    expect(parts).toContain("Sources: Trakt"); // only the runnable one is advertised as active
    expect(parts).toContain("Needs setup: AI web search"); // the dead one is flagged, never claimed
  });

  it("drops the AI instructions badge on a seasonal row, which never uses web search", () => {
    const own = { ai_instructions: { mode: "own", text: "Keep it cosy" } } as const;
    const seasonal = rowOverrides(
      collection({ candidate_sources: ["trakt", "llm_web"], seasons: ["halloween"], ...own }),
      LIBRARIES,
    );
    expect(seasonal).not.toContain("AI instructions: own");
    const plain = rowOverrides(collection({ candidate_sources: ["trakt", "llm_web"], ...own }), LIBRARIES);
    expect(plain).toContain("AI instructions: own");
  });

  it("badges a row's own AI instructions, but not one on the default", () => {
    expect(
      rowOverrides(collection({ ai_instructions: { mode: "add", text: "x" } }), LIBRARIES),
    ).toContain("AI instructions: adds to the default");
    expect(
      rowOverrides(collection({ ai_instructions: { mode: "own", text: "x" } }), LIBRARIES),
    ).toContain("AI instructions: own");
    const onDefault = rowOverrides(
      collection({ ai_instructions: { mode: "default", text: "" } }),
      LIBRARIES,
    );
    expect(onDefault).not.toContain("AI instructions: adds to the default");
    expect(onDefault).not.toContain("AI instructions: own");
  });

  it("badges length, year and rating limits only when set", () => {
    expect(
      rowOverrides(
        collection({ max_runtime: 120, min_year: 1990, max_year: 2010, min_rating: 7 }),
        LIBRARIES,
      ),
    ).toEqual(["Max length 120 min", "Released 1990-2010", "Rating 7+"]);
    expect(rowOverrides(collection({ min_year: 1990 }), LIBRARIES)).toEqual(["From 1990"]);
    expect(rowOverrides(collection({ max_year: 2010 }), LIBRARIES)).toEqual(["Up to 2010"]);
    expect(
      rowOverrides(
        collection({ max_runtime: null, min_year: null, max_year: null, min_rating: null }),
        LIBRARIES,
      ),
    ).toEqual([]);
  });

  it("badges AI instructions only when the row uses AI web search", () => {
    const own = { ai_instructions: { mode: "own", text: "x" } } as const;
    const withSearch = rowOverrides(
      collection({ ...own, candidate_sources: ["llm_web"] }),
      LIBRARIES,
      {},
    );
    expect(withSearch).toContain("AI instructions: own");
    const withoutSearch = rowOverrides(
      collection({ ...own, candidate_sources: ["trakt"] }),
      LIBRARIES,
      {},
    );
    expect(withoutSearch).not.toContain("AI instructions: own");
    // No sources of its own: it follows the global set, which decides.
    expect(
      rowOverrides(collection(own), LIBRARIES, { "candidates.sources": ["llm_web"] }),
    ).toContain("AI instructions: own");
    expect(
      rowOverrides(collection(own), LIBRARIES, { "candidates.sources": ["tmdb_similar"] }),
    ).not.toContain("AI instructions: own");
  });

  it("names the libraries a row is pinned to", () => {
    const parts = rowOverrides(collection({ library_keys: ["2"] }), LIBRARIES);
    expect(parts).toContain("Libraries: 4K Movies");
  });

  it("falls back to the key for a library the server no longer reports", () => {
    const parts = rowOverrides(collection({ library_keys: ["9"] }), LIBRARIES);
    expect(parts).toContain("Libraries: Library 9");
  });

  it("badges a row's own watched cap tersely, by percentage", () => {
    expect(rowOverrides(collection({ watched_pct: 0 }), LIBRARIES)).toContain(
      "Watched: all fresh",
    );
    expect(
      rowOverrides(collection({ watched_pct: 0.25 }), LIBRARIES),
    ).toContain("Watched: ≤25%");
    expect(rowOverrides(collection({ watched_pct: 1 }), LIBRARIES)).toContain(
      "Watched: no filter",
    );
  });

  it("shows no watched badge when the row inherits the global cap", () => {
    expect(rowOverrides(collection({ watched_pct: null }), LIBRARIES)).toEqual(
      [],
    );
  });

  it("badges a row's own cadence override, but not when it inherits the global one", () => {
    expect(rowOverrides(collection({ refresh_days: 0 }), LIBRARIES)).toContain(
      "Titles refresh: never",
    );
    expect(rowOverrides(collection({ refresh_days: 7 }), LIBRARIES)).toContain(
      "Titles refresh: every 7 days",
    );
    expect(rowOverrides(collection({ refresh_days: 1 }), LIBRARIES)).toContain(
      "Titles refresh: nightly",
    );
    expect(rowOverrides(collection({ refresh_days: null }), LIBRARIES)).toEqual(
      [],
    );
  });

  it("badges a narrowed placement and a pinned row, but not the default both/unpinned", () => {
    // Same placement for both -> simple badge
    expect(
      rowOverrides(
        collection({ placement: "home", placement_friends: "home" }),
        LIBRARIES,
      ),
    ).toContain("Shows on: Home screen");
    // Split placement -> shows both
    expect(
      rowOverrides(
        collection({ placement: "library", placement_friends: "both" }),
        LIBRARIES,
      ),
    ).toContain("Owner: Recommended shelf · Everyone else: Home screen and Recommended shelf");
    // The engine never reads `pin_top`, so a row carrying only that is not pinned anywhere.
    expect(rowOverrides(collection({ pin_top: true }), LIBRARIES)).not.toContain(
      "Pinned to top",
    );
    // Defaults (both/both / not pinned) add nothing.
    expect(
      rowOverrides(
        collection({
          placement: "both",
          placement_friends: "both",
          pin_top: false,
        }),
        LIBRARIES,
      ),
    ).toEqual([]);
  });

  it("badges the watched override even on the default row — the engine honours it there", () => {
    const parts = rowOverrides(
      collection({ slug: "picked", watched_pct: 0 }),
      LIBRARIES,
    );
    expect(parts).toContain("Watched: all fresh");
  });

  it("withholds the libraries part until the library list has loaded (no raw section keys)", () => {
    expect(rowOverrides(collection({ library_keys: ["2"] }), null)).toEqual([]);
  });

  it("lists every override at once", () => {
    const parts = rowOverrides(
      collection({
        candidate_sources: ["trakt"],
        library_keys: ["2"],
        watched_pct: 0,
        refresh_days: 1,
      }),
      LIBRARIES,
    );
    expect(parts).toEqual([
      "Sources: Trakt",
      "Libraries: 4K Movies",
      "Watched: all fresh",
      "Titles refresh: nightly",
    ]);
  });

  it("badges a rewatch row by what it IS, not by the cap that enables it", () => {
    // "Watched: no filter" describes plumbing — on a rewatch row watched_pct only stops the pool
    // dropping finished titles. Showing both would read as two competing settings.
    const base = {
      ...blankInput(),
      rewatch: true,
      watched_pct: 1,
    };
    const parts = rowOverrides(
      base as unknown as Parameters<typeof rowOverrides>[0],
      null,
    );

    // Worded as the row editor's own switch is. "Rewatches first" was our name for the ordering
    // rule and meant nothing on a card (audit finding, Sep 2026).
    expect(parts).toContain("“Watch it again” row");
    expect(parts.some((p) => /Watched:/.test(p))).toBe(false);
  });

  it("names the scope of each seed-count badge, so two counts of watches cannot be confused", () => {
    // These read "Recent watches: 3" and "Built from 1 watch" — two numbers of watches on one card,
    // neither saying what counted them. One governs every source; the other is the slice of it the
    // AI web search looks up (`candidates.py` searches `seeds[:recent_count]`).
    const parts = rowOverrides(
      {
        ...blankInput(),
        max_seeds: 30,
        recent_count: 3,
      } as unknown as Parameters<typeof rowOverrides>[0],
      null,
    );

    expect(parts).toContain("All sources: 30 watches");
    expect(parts).toContain("AI web search: 3 watches");
    // The broader one leads, as it does in Settings — the narrower is a slice of it.
    expect(parts.indexOf("All sources: 30 watches")).toBeLessThan(
      parts.indexOf("AI web search: 3 watches"),
    );
  });

  it("badges a row's own history mix, and nothing when it follows the server", () => {
    const own = rowOverrides(
      { ...blankInput(), favourite_count: 6, older_count: 3 } as unknown as Parameters<typeof rowOverrides>[0],
      null,
    );
    expect(own).toContain("History mix: 6 favourites, 3 older");
    const inherit = rowOverrides(blankInput() as unknown as Parameters<typeof rowOverrides>[0], null);
    expect(inherit.some((part) => part.startsWith("History mix"))).toBe(false);
  });

  it("keeps the singular for a one-watch row", () => {
    const parts = rowOverrides(
      {
        ...blankInput(),
        max_seeds: 1,
        recent_count: 1,
      } as unknown as Parameters<typeof rowOverrides>[0],
      null,
    );

    expect(parts).toContain("All sources: 1 watch");
    expect(parts).toContain("AI web search: 1 watch");
  });

  it("badges an unstarted-only row", () => {
    const parts = rowOverrides(
      { ...blankInput(), unstarted_only: true } as unknown as Parameters<
        typeof rowOverrides
      >[0],
      null,
    );
    expect(parts).toContain("Never started only");
  });
});

describe("rowOverrides covers every setting of a row, or says why not", () => {
  // Each key holds a value that differs from the default, or null where the card deliberately says nothing:
  // the row's identity and schedule, a kind's own fields, an AI row's theme, and the over-time settings
  // this row does not have (`ai-row-overrides.test.ts`).
  // Keyed by the whole input, so a new field fails the type check until it is put on one side.
  const CHANGED: { [K in keyof CollectionInput]: { value: CollectionInput[K] } | null } = {
    name: null,
    defer_rename: null,
    build: null,
    audience: null,
    audience_user_ids: null,
    enabled: null,
    schedule: null,
    size: null,
    media: null,
    sort_order: null,
    name_template: null,
    fallback_name: null,
    description: null,
    sort_title_prefix: null,
    min_watchers: null,
    request_tag: null,
    poster: null,
    requests_row: null,
    requests_window_days: null,
    requests_tag_pattern: null,
    requests_early_refresh: null,
    watchlist_row: null,
    rewatch_cooldown_days: null,
    seasons: null,
    season_lead_days: null,
    season_after_days: null,
    pin_top: null,
    theme_id: null,
    theme_mode: null,
    explore_brief: null,
    theme_days: null,
    refresh_share: null,
    repeat_cooldown_days: null,
    avoid_rows: null,
    candidate_sources: { value: ["trakt"] },
    library_keys: { value: ["2"] },
    watched_pct: { value: 0.5 },
    rewatch: { value: true },
    unstarted_only: { value: true },
    refresh_days: { value: 3 },
    idle_hold_days: { value: 14 },
    recency: { value: 2 },
    recent_count: { value: 3 },
    favourite_count: { value: 2 },
    older_count: { value: 2 },
    max_seeds: { value: 5 },
    max_runtime: { value: 90 },
    min_year: { value: 1990 },
    max_year: { value: 2010 },
    min_rating: { value: 7 },
    cold_start: { value: "skip" },
    req_min_rating: { value: 7 },
    req_min_votes: { value: 100 },
    req_min_demand: { value: 2 },
    req_min_year: { value: 1990 },
    req_max_year: { value: 2010 },
    req_auto_send: { value: false },
    req_auto_min_demand: { value: 3 },
    req_auto_min_rating: { value: 8 },
    req_max_per_row: { value: 4 },
    req_radarr_quality_profile_id: { value: 2 },
    req_radarr_root_folder: { value: "/data/movies" },
    req_sonarr_quality_profile_id: { value: 2 },
    req_sonarr_root_folder: { value: "/data/shows" },
    req_sonarr_monitor: { value: "all" },
    req_season_count: { value: 2 },
    req_language_mode: { value: "prefer" },
    req_preferred_languages: { value: ["en"] },
    req_min_rating_other: { value: 8 },
    req_skip_library_keys: { value: ["2"] },
    req_auto_user_tag: { value: false },
    seed_window: { value: 3 },
    pick_order: { value: "shuffle" },
    sorted_by: { value: "plex" },
    placement: { value: "home" },
    placement_friends: { value: "home" },
    show_days: { value: ["mon"] as unknown as CollectionInput["show_days"] },
    hub_anchor: { value: { "1": { top: true } } as unknown as CollectionInput["hub_anchor"] },
    ai_instructions: { value: { mode: "own", text: "Only comedies." } },
  };

  const badges = (patch: Partial<Collection>) => rowOverrides(fullCollection(patch), LIBRARIES);
  const badged = Object.entries(CHANGED).flatMap(([key, change]) => (change ? [[key, change.value] as const] : []));

  it.each(badged)("badges %s", (key, value) => {
    expect(badges({ [key]: value })).not.toEqual(badges({}));
  });

  it("says who sorts a row, what order it is in and how long it holds", () => {
    expect(badges({ sorted_by: "plex", pick_order: "newest", idle_hold_days: 0 })).toEqual([
      "Hold for inactive people: off",
      "Order: Newest released",
      "Sorted by Plex",
    ]);
  });

  it("badges nothing the engine ignores on this kind of row", () => {
    const requests = badges({ requests_row: true, pick_order: "shuffle", req_min_rating: 7, idle_hold_days: 14 });
    expect(requests).toEqual([]);
    expect(badges({ build: "shared", idle_hold_days: 14, req_max_per_row: 4 })).toEqual([]);
  });
});
