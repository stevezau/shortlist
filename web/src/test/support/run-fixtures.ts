import type { Pick, RunDetail, RunUserResult } from "@/lib/types";

/**
 * A finished, successful run with no people and no rows. Both builders spell out every field with no
 * cast, so a field the server adds fails the type check here rather than going missing in each file.
 */
export function makeRun(patch: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 1,
    trigger: "manual",
    status: "ok",
    dry_run: false,
    started_at: "2026-08-18T04:18:00Z",
    began_at: "2026-08-18T04:18:00Z",
    finished_at: "2026-08-18T04:24:00Z",
    stats: { users_ok: 0, users_error: 0 },
    users: [],
    shared_rows: [],
    error: null,
    promotion_blockers: [],
    privacy: null,
    ...patch,
  };
}

/** One person's successful result in a run, with nothing gathered and nothing delivered. */
export function makeRunUser(patch: Partial<RunUserResult> = {}): RunUserResult {
  return {
    username: "sarah",
    slug: "sarah",
    display_name: "Sarah",
    status: "ok",
    error: null,
    shareable_error: null,
    reason: null,
    rows_considered: {},
    duration_ms: 100,
    llm_tokens: 0,
    llm_tokens_by_step: {},
    exa_searches: 0,
    has_trace: false,
    diff: {},
    cost: null,
    exclusions_skipped: [],
    picks: [],
    breakdown: [],
    ...patch,
  };
}

/** A run's person known by their slug. */
export function person(slug: string, patch: Partial<RunUserResult> = {}): RunUserResult {
  return makeRunUser({ slug, username: slug, display_name: slug, ...patch });
}

/** One title in a row, with nothing known about it beyond its place and name. */
export function makePick(patch: Partial<Pick> = {}): Pick {
  return {
    rank: 1,
    title: "Sicario",
    reason: "",
    // 0 = never matched to a library item, so no poster is requested.
    rating_key: 0,
    seed_title: null,
    sources: [],
    affinity: null,
    ...patch,
  };
}

type Entry = RunUserResult["breakdown"][number];

/** What a run did to one row in one library; by default the Movies library of `picked`, unchanged. */
export function makeEntry(patch: Partial<Entry> = {}): Entry {
  return {
    row_slug: "picked",
    row_title: "Picked for You",
    library_key: "1",
    library_title: "Movies",
    added: [],
    removed: [],
    kept: [],
    deleted: [],
    created: false,
    picks: [],
    ...patch,
  };
}

/**
 * A run for the RunStatTiles files, which vary `stats` and top-level fields with what a historic or
 * broken run really stored (missing counts, odd shapes), so those two are taken untyped.
 */
export function makeTilesRun(patch: Record<string, unknown> = {}, stats: Record<string, unknown> = {}): RunDetail {
  return makeRun({
    stats: {
      users_ok: 1,
      users_error: 0,
      titles_requested: 0,
      // Emitted by every current run; 0 means "known: nothing is waiting", which is what separates
      // a current run from a historic one that cannot say either way.
      requests_queued: 0,
      ...stats,
    },
    ...(patch as Partial<RunDetail>),
  });
}
