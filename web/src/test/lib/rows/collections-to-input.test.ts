import { describe, expect, it } from "vitest";

import { blankInput, toInput } from "@/lib/rows/collections";
import type { Collection, CollectionInput } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";

/**
 * The editor, the on/off switch and the unsaved-changes check all send or compare `toInput(row)`, so a
 * field mapped wrongly there is wrong on both sides of every "opening a row changes nothing" test.
 */

/** Fields `toInput` changes on purpose, each with what it must send instead. */
type Reshaped = "defer_rename" | "poster" | "ai_instructions";

/** A value unlike the blank row's for every other field, so a dropped or crossed mapping shows. */
const STORED: Required<Omit<CollectionInput, Reshaped>> = {
  name: "Sunday Picks",
  build: "shared",
  audience: "subset",
  audience_user_ids: [3],
  enabled: false,
  schedule: "0 5 * * 1",
  size: 22,
  media: "movie",
  sort_order: 4,
  name_template: "{library_name} Sunday",
  fallback_name: "Sunday",
  description: "Picked on Sundays",
  sort_title_prefix: "!01_",
  min_watchers: 5,
  request_tag: "family",
  candidate_sources: ["llm_web"],
  library_keys: ["2"],
  watched_pct: 0.3,
  rewatch: true,
  rewatch_cooldown_days: 45,
  requests_row: true,
  requests_window_days: 14,
  requests_tag_pattern: "for-{user}",
  requests_early_refresh: false,
  watchlist_row: true,
  trailer_row: true,
  titles_from: "both",
  unstarted_only: true,
  refresh_days: 5,
  idle_hold_days: 10,
  recency: 0.4,
  recent_count: 6,
  favourite_count: 7,
  older_count: 8,
  max_seeds: 12,
  max_runtime: 140,
  min_year: 1980,
  max_year: 1999,
  min_rating: 6.1,
  cold_start: "skip",
  req_min_rating: 6.5,
  req_min_votes: 200,
  req_min_demand: 2,
  req_min_year: 1990,
  req_max_year: 2020,
  req_auto_send: true,
  req_auto_min_demand: 3,
  req_auto_min_rating: 7.5,
  req_max_per_row: 9,
  req_radarr_quality_profile_id: 11,
  req_radarr_root_folder: "/data/Kids Movies",
  req_sonarr_quality_profile_id: 13,
  req_sonarr_root_folder: "/data/Kids TV",
  req_sonarr_monitor: "firstSeason",
  req_season_count: 2,
  req_language_mode: "prefer",
  req_preferred_languages: ["fr"],
  req_min_rating_other: 8,
  req_skip_library_keys: ["3"],
  req_auto_user_tag: false,
  seed_window: 3,
  pick_order: "rating",
  sorted_by: "plex",
  hide_watched: true,
  popular_days: 90,
  triggers: [
    {
      event: "finished_film",
      genres: ["Horror"],
      genre_rule: "except",
      libraries: ["1"],
      any_library: true,
      in_row: true,
    },
  ],
  trigger_gap_minutes: 30,
  placement: "library",
  placement_friends: "home",
  show_days: [1, 3],
  seasons: ["halloween"],
  season_lead_days: 21,
  season_after_days: 2,
  hub_anchor: { "1": { top: true } } as unknown as CollectionInput["hub_anchor"],
  theme_id: 5,
  theme_mode: "explore",
  explore_brief: "Slow burns",
  agent_prompt: "What everyone is talking about",
  agent_scope: "person",
  agent_tools: ["trending"],
  agent_max_steps: 6,
  agent_max_tokens: 50000,
  agent_max_searches: 3,
  agent_history: 100,
  agent_ask_missing: true,
  theme_days: 9,
  min_titles: 6,
  refresh_share: 0.5,
  repeat_cooldown_days: 60,
  avoid_rows: ["picked"],
};

describe("toInput", () => {
  const poster = { mode: "ai", title: "Picks", subtitle: "For you", style: "noir", has_image: true, image_version: null } as const;
  const instructions = { mode: "own", text: "Favour classics.", extra: "not a request field" } as const;
  const sent = toInput(fullCollection({ ...(STORED as Partial<Collection>), poster, ai_instructions: instructions }));

  it("has a case for every field the editor sends", () => {
    const covered = [...Object.keys(STORED), "defer_rename", "poster", "ai_instructions"];
    expect(Object.keys(sent).sort()).toEqual(covered.sort());
  });

  it.each(Object.keys(STORED) as (keyof typeof STORED)[])("carries the row's own %s", (key) => {
    expect(STORED[key]).not.toEqual(blankInput()[key]);
    expect(sent[key]).toEqual(STORED[key]);
  });

  it("reshapes only the three fields the request model differs on", () => {
    expect(sent.defer_rename).toBe(false);
    expect(sent.poster).toEqual({ mode: "ai", title: "Picks", subtitle: "For you", style: "noir" });
    expect(sent.ai_instructions).toEqual({ mode: "own", text: "Favour classics." });
  });
});
