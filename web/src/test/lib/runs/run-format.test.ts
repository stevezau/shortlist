import { describe, expect, it } from "vitest";

import {
  currentPhase,
  inFlight,
  lastRunLikeThis,
  startedLatest,
  errorBucket,
  friendlyError,
  runRefetchIntervalMs,
  runsListRefetchIntervalMs,
  tokenSteps,
} from "@/lib/runs/run-format";
import type { RunDetail, RunLogEntry } from "@/lib/types";
import { makeRun } from "@/test/support/run-fixtures";

describe("friendlyError", () => {
  it("recognises a 500, a timeout and a 429 with their own sentence", () => {
    expect(friendlyError("HTTP 500 internal_server_error")).toMatch(
      /500 error/,
    );
    expect(friendlyError("request timed out after 30s")).toMatch(/timed out/);
    expect(friendlyError("429 too many requests")).toMatch(/rate-limited/);
  });

  it.each(["promote: NotFound: (404) not_found", "promote: ReadTimeout: timed out", "promote: HTTPError: (503) busy"])(
    "says the row is not on Home when that step failed, whatever the cause: %s",
    (raw) => {
      expect(friendlyError(raw)).toBe("Plex didn’t put this row on Home. The full error says why.");
    },
  );

  it.each([
    "privacy sync for sarah: BadRequest: (400) bad_request",
    "privacy sync for sarah: ReadTimeout: timed out",
    "read-back missing excludes ['shortlist_mike'] on filterMovies for account 201",
  ])("names the share filter when plex.tv didn’t confirm it, whatever the cause: %s", (raw) => {
    expect(friendlyError(raw)).toMatch(/^plex\.tv didn’t confirm this person’s share filter, so this run put no rows on Home\./);
  });

  it("keeps a failed build's own sentence when Home failed after it", () => {
    expect(friendlyError("ReadTimeout: timed out | promote: NotFound: (404) not_found")).toMatch(/timed out while this row was being built/);
  });

  it("falls back to one generic sentence for anything unrecognised", () => {
    expect(friendlyError("KeyError: 'ratingKey'")).toBe(
      "Couldn’t build this person’s row. See the log for the error.",
    );
    expect(friendlyError("ValueError: bad guid")).toBe(
      "Couldn’t build this person’s row. See the log for the error.",
    );
  });

  it.each(["ConnectionError: HTTPConnectionPool(host='pms')", "connection refused to 10.0.0.5:32400"])(
    "says to check a server that couldn’t be reached: %s",
    (raw) => {
      expect(friendlyError(raw)).toMatch(/couldn’t be reached.*Check it is running, then run again\./);
    },
  );
});

describe("errorBucket — only recognised errors count as 'the same problem'", () => {
  it("groups two different raw 500s into the same bucket", () => {
    expect(errorBucket("HTTP 500 while updating collection 123")).toBe(
      errorBucket("HTTP 500 while updating collection 456"),
    );
  });

  it("does not group unrelated unrecognised errors — the bug this fixes", () => {
    // Both fell through to friendlyError's one generic sentence before this fix, so bucketing on
    // that return value (the old errorBucket) merged them into a false "same problem" claim.
    const a = errorBucket("KeyError: 'ratingKey'");
    const b = errorBucket("ValueError: bad guid");
    const c = errorBucket("AttributeError: NoneType has no attribute 'guid'");
    expect(a).toBeNull();
    expect(b).toBeNull();
    expect(c).toBeNull();
    // null !== null is false in a Map key sense (Map treats null as one key), so the CALLER must
    // treat a null bucket as "never counted" rather than grouping every unrecognised error together.
    // errorBucket itself only promises: recognised errors bucket by class, everything else is null.
  });

  it("keeps the three recognised classes distinct from one another", () => {
    const classes = new Set([
      errorBucket("HTTP 500"),
      errorBucket("timed out"),
      errorBucket("429 too many requests"),
    ]);
    expect(classes.size).toBe(3);
  });
});

describe("friendlyError on the engine's own messages", () => {
  const sources = (detail: string) =>
    `NothingToBuildFrom: RuntimeError: every candidate source failed, so no candidates were gathered (${detail})`;
  const tmdbDown =
    "tmdb_discover: RuntimeError: TMDB API error HTTP 503 for /discover/movie; " +
    "tmdb_similar: RuntimeError: TMDB API error HTTP 503 for /movie/1/similar";

  it("names the sources that failed, and blames neither Plex nor a write", () => {
    expect(friendlyError(sources(`llm_web: ReadTimeout: timed out; ${tmdbDown}`))).toBe(
      "Couldn’t get suggestions from AI web search and TMDB, so the row was left as it was. This usually clears on the next run.",
    );
  });

  it("groups people whose same sources failed, and not those whose sources differ", () => {
    expect(errorBucket(sources(tmdbDown))).toBe(errorBucket(sources("tmdb_similar: ConnectError: refused")));
    expect(errorBucket(sources(tmdbDown))).not.toBe(errorBucket(sources("trakt: TraktError: Trakt unreachable")));
  });

  it.each([
    ["HTTPStatusError: Server error '502 Bad Gateway' for url 'http://plex/x'", "502"],
    ["BadRequest: (500) internal_server_error; http://plex/x", "500"],
    ["RuntimeError: TMDB API error HTTP 503 for /movie/1", "503"],
  ])("prints the status %s carries", (raw, status) => {
    expect(friendlyError(raw)).toContain(`returned a ${status} error`);
    expect(friendlyError(raw)).not.toMatch(/Plex|writ/);
  });

  it("does not read a title id in a path as a status", () => {
    expect(errorBucket("RuntimeError: TMDB API error HTTP 404 for /movie/503")).toBeNull();
    expect(errorBucket("RuntimeError: TMDB API error HTTP 404 for /tv/429/similar")).toBeNull();
  });
});

describe("tokenSteps", () => {
  it("words each step that spent tokens, and says nothing about a lone web search", () => {
    expect(tokenSteps({ curate: 251295, llm_web: 126133, llm_library: 0 })).toEqual([
      "final picks 251,295",
      "web search 126,133",
    ]);
    expect(tokenSteps({ llm_web: 360939, curate: 0 })).toEqual([]);
    expect(tokenSteps(undefined)).toEqual([]);
  });
});

function entry(patch: Partial<RunLogEntry>): RunLogEntry {
  return {
    seq: 0,
    ts: "2026-07-15T04:18:00Z",
    run_id: 2,
    user: "sarah",
    stage: "history",
    counts: {},
    ...patch,
  };
}

/** A run whose roster is `slugs`, with `finishedSlugs` already reported on. The header counts off
 *  these two fields, exactly as the Rows tab does. */
function runWith(slugs: string[], finishedSlugs: string[] = []): RunDetail {
  return {
    stats: { expected_users: slugs.map((slug) => ({ slug })) },
    users: finishedSlugs.map((slug) => ({ slug, status: "ok" })),
    shared_rows: [],
  } as unknown as RunDetail;
}

describe("currentPhase", () => {
  it("names the latest tail stage, not a per-person one", () => {
    const phase = currentPhase(runWith(["sarah"], ["sarah"]), [
      entry({ user: "sarah", stage: "curating" }),
      entry({ user: "Shortlist", stage: "converging" }),
    ]);
    expect(phase?.label).toMatch(/stranded/i);
    expect(phase?.tail).toBe(true);
  });

  it("returns null once the server-wide finished marker is the latest", () => {
    const phase = currentPhase(runWith(["sarah"], ["sarah"]), [
      entry({ user: "Shortlist", stage: "converging" }),
      entry({ user: "Shortlist", stage: "finished" }),
    ]);
    expect(phase).toBeNull();
  });

  it("returns null with nothing but queued people recorded yet", () => {
    expect(
      currentPhase(runWith(["sarah", "mike"]), [
        entry({ user: "sarah", stage: "queued" }),
        entry({ user: "mike", stage: "queued" }),
      ]),
    ).toBeNull();
  });

  it("keeps naming setup while the run is between preparing and its first person", () => {
    const phase = currentPhase(runWith(["sarah"]), [
      entry({ user: "sarah", stage: "queued" }),
      entry({ user: "Shortlist", stage: "preparing" }),
    ]);
    expect(phase?.label).toMatch(/reading your libraries/i);
    expect(phase?.tail).toBe(false);
  });

  it("does not let the LIBRARY INDEX start the per-user stretch or pad its total", () => {
    // `build_indexes` narrates under the SECTION TITLE, not a slug (in the pipeline), and it
    // runs inside `preparing`. Counting log subjects made "Movies"/"TV Shows" two extra people AND
    // declared the run was building rows while it was still reading libraries.
    const phase = currentPhase(runWith(["sarah", "mike", "ana"]), [
      entry({ user: "sarah", stage: "queued" }),
      entry({ user: "mike", stage: "queued" }),
      entry({ user: "ana", stage: "queued" }),
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "Movies", stage: "indexing" }),
      entry({ user: "TV Shows", stage: "indexed", counts: { items: 900 } }),
    ]);
    expect(phase).toEqual({
      label: "getting ready: reading your libraries",
      tail: false,
    });
  });

  it("does not let a SHARED row start the per-user stretch either", () => {
    // A shared row narrates under `shared_<row>` (the `_shared_row` builder in the engine's rows module). It is the ONLY non-server
    // subject here on purpose: with a real person's line in the fixture too, the start gate would
    // be satisfied regardless and this would pin nothing.
    const phase = currentPhase(runWith(["sarah", "mike", "ana"]), [
      entry({ user: "sarah", stage: "queued" }),
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "shared_popular", stage: "delivering" }),
    ]);
    expect(phase).toEqual({
      label: "getting ready: reading your libraries",
      tail: false,
    });
  });

  it("names the shared-row build instead of freezing on 'N of N people done'", () => {
    // Between the last person's terminal emit and `users_done`, `_deliver_phase` is still building
    // shared rows — which belong to no person, so the people count cannot move. The header used to
    // sit on "3 of 3 people done" for the whole window, which is the wedged look it exists to fix.
    const run = {
      stats: {
        expected_users: ["sarah", "mike", "ana"].map((slug) => ({ slug })),
        expected_rows: [
          { slug: "picked" },
          { slug: "popular", build: "shared" },
        ],
      },
      users: ["sarah", "mike", "ana"].map((slug) => ({ slug, status: "ok" })),
      shared_rows: [],
    } as unknown as RunDetail;
    const phase = currentPhase(run, [
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "ana", stage: "done" }),
      entry({ user: "shared_popular", stage: "delivering" }),
    ]);
    expect(phase).toEqual({ label: "building the shared row", tail: false });
  });

  it("keeps the people line at N of N when the run has no shared row to build", () => {
    const phase = currentPhase(runWith(["sarah", "mike"], ["sarah", "mike"]), [
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "mike", stage: "done" }),
    ]);
    expect(phase?.label).toBe("building rows: 2 of 2 people done");
  });

  it("counts people once anyone has started, rather than repeating a stale preparing", () => {
    // Run #10: `preparing` is the newest SERVER line for the entire per-user stretch, so reading
    // back to it reported "getting ready: reading your libraries" 9 people into 46, under a
    // "Finishing up" lead-in. Neither half was true.
    const phase = currentPhase(runWith(["sarah", "mike", "ana"], ["sarah"]), [
      entry({ user: "sarah", stage: "queued" }),
      entry({ user: "mike", stage: "queued" }),
      entry({ user: "ana", stage: "queued" }),
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "sarah", stage: "history" }),
      entry({ user: "sarah", stage: "done" }),
      entry({ user: "mike", stage: "curating" }),
    ]);
    expect(phase).toEqual({
      label: "building rows: 1 of 3 people done",
      tail: false,
    });
  });

  it("counts a person the run has reported on however it ended", () => {
    // skipped and error are terminal too — a run of 3 where 2 failed is not "0 of 3 done".
    const run = {
      stats: {
        expected_users: ["sarah", "mike", "ana"].map((slug) => ({ slug })),
      },
      users: [
        { slug: "sarah", status: "skipped" },
        { slug: "mike", status: "error" },
        { slug: "ana", status: "pending" },
      ],
      shared_rows: [],
    } as unknown as RunDetail;
    const phase = currentPhase(run, [
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "ana", stage: "delivering" }),
    ]);
    expect(phase?.label).toBe("building rows: 2 of 3 people done");
  });

  it("hands back to the tail the moment users_done lands", () => {
    const phase = currentPhase(runWith(["sarah"], ["sarah"]), [
      entry({ user: "sarah", stage: "queued" }),
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "sarah", stage: "done" }),
      entry({
        user: "Shortlist",
        stage: "filters",
        counts: { done: 12, total: 46 },
      }),
    ]);
    expect(phase).toEqual({
      label: "merging share filters 12/46",
      tail: true,
    });
  });

  it("counts nothing rather than 'N of N' when the run declared no roster", () => {
    // A run recorded before `expected_users` existed. Counting `run.users` instead looks like a
    // safe fallback and is not: the pending entries there are synthesised FROM that same roster, so
    // without it everyone present reads as finished and a run mid-flight claims it is done. Falling
    // through to the server's own phase understates what is happening; it does not misstate it.
    const run = {
      stats: {},
      users: [
        { slug: "sarah", status: "ok" },
        { slug: "mike", status: "ok" },
      ],
      shared_rows: [],
    } as unknown as RunDetail;
    const phase = currentPhase(run, [
      entry({ user: "Shortlist", stage: "preparing" }),
      entry({ user: "mike", stage: "curating" }),
    ]);
    expect(phase?.label).toBe("getting ready: reading your libraries");
  });
});
/** Run #10 on the owner's server, 2026-08-17 — 46 people, 94m26s, replayed from the shape its real
 *  522-line log had. The run this whole fix came from: it spent 5037s (84 min) with `preparing` as
 *  the newest server line and 572s more with a single `ordering` line, so the header was wrong or
 *  frozen for all but a few seconds of it.
 *
 *  The roster comes from `stats.expected_users`, written at queue time AND at start
 *  (run_service) and dropped only when run_persistence's finalize reassigns `run.stats` whole
 *  at finalize — the same moment `finished_at` is set and this header stops rendering. `run.users`
 *  grows as people finish because `ctx.on_user_done` persists each person BEFORE their terminal
 *  emit (`ctx.on_user_done` fires before the per-user terminal `_emit` in the pipeline), so a person present in the log is present in the payload.
 */
describe("currentPhase — replaying run #10", () => {
  const ROSTER = Array.from({ length: 46 }, (_, i) => `person${i + 1}`);
  const line = (user: string, stage: string, counts = {}) =>
    entry({ user, stage, counts });

  /** The run as the page saw it when `done` people had finished. */
  const runAt = (done: number): RunDetail =>
    ({
      stats: {
        expected_users: ROSTER.map((slug) => ({ slug })),
        expected_rows: [
          { slug: "picked", build: "per_person" },
          { slug: "because", build: "per_person" },
          { slug: "popular", build: "shared" },
        ],
      },
      users: ROSTER.slice(0, done).map((slug) => ({ slug, status: "ok" })),
      shared_rows: [],
    }) as unknown as RunDetail;

  const history = ROSTER.map((_, i) =>
    line("Shortlist", "reading_history", { done: i + 1, total: 46 }),
  );
  const queued = ROSTER.map((slug) => line(slug, "queued"));
  const preparing = [line("Shortlist", "preparing")];
  const through = (n: number) =>
    ROSTER.slice(0, n).flatMap((slug) => [
      line(slug, "history"),
      line(slug, "curating"),
      line(slug, "done"),
    ]);

  it("names the watch-history pre-read before anyone is queued", () => {
    expect(currentPhase(runAt(0), history)).toEqual({
      label: "reading watch history 46/46",
      tail: false,
    });
  });

  it("names the index build between queueing and the first person", () => {
    expect(
      currentPhase(runAt(0), [...history, ...queued, ...preparing]),
    ).toEqual({
      label: "getting ready: reading your libraries",
      tail: false,
    });
  });

  it("reproduces the reported screenshot — 9 people in, NOT 'finishing up'", () => {
    // What the owner saw: "Finishing up · getting ready: reading your libraries", beside a Rows
    // tab correctly reading "9 of 46 people done". This is that exact moment.
    const phase = currentPhase(runAt(9), [
      ...history,
      ...queued,
      ...preparing,
      ...through(9),
    ]);
    expect(phase).toEqual({
      label: "building rows: 9 of 46 people done",
      tail: false,
    });
  });

  it("names the shared-row build in the gap before users_done", () => {
    expect(
      currentPhase(runAt(46), [
        ...history,
        ...queued,
        ...preparing,
        ...through(46),
        line("shared_popular", "delivering"),
      ]),
    ).toEqual({ label: "building the shared row", tail: false });
  });

  it("only says 'Finishing up' once the tail actually starts", () => {
    const tail = [
      ...history,
      ...queued,
      ...preparing,
      ...through(46),
      line("Shortlist", "users_done", { done: 46, total: 46 }),
      line("Shortlist", "filters", { done: 12, total: 46 }),
    ];
    expect(currentPhase(runAt(46), tail)).toEqual({
      label: "merging share filters 12/46",
      tail: true,
    });
    // The 572-second phase the owner watched sit still. 186 collections = 46 people x 2 rows x 2
    // libraries, plus the shared row in each.
    expect(
      currentPhase(runAt(46), [
        ...tail,
        line("Shortlist", "ordering", { done: 40, total: 186 }),
      ]),
    ).toEqual({ label: "ordering rows 40/186", tail: true });
  });

  it("goes quiet on the finished marker", () => {
    expect(
      currentPhase(runAt(46), [
        ...history,
        ...preparing,
        ...through(46),
        line("Shortlist", "finished", { ok: 46, failed: 0, seconds: 5666 }),
      ]),
    ).toBeNull();
  });
});

/**
 * The fallback poll for a run in flight, pinned.
 *
 * The ONLY other thing that refreshes a running run is the live SSE stream, and `EventSource`
 * replays nothing it missed while disconnected — so when the stream itself is down, a finished run
 * reads "Running" with a ticking timer until someone reloads. That is the production symptom seen on 2026-08-13
 * (a cancel that HAD worked looked like one that was ignored), reachable through a dropped
 * connection rather than through an idle one.
 *
 * The exported rule is asserted, never a copy of it — the same reasoning as
 * `arr-status-polling.test.ts`, which pins the other polling predicate in this app.
 */
describe("run polling fallback", () => {
  const running = { finished_at: null };
  const finished = { finished_at: "2026-07-15T04:21:00Z" };

  it("polls while a run has not finished", () => {
    expect(runRefetchIntervalMs(running)).toBe(5_000);
  });

  it("stops polling once the run has a finished_at", () => {
    // A settled run never changes again, so a timer here is a forever-fetch of a constant.
    expect(runRefetchIntervalMs(finished)).toBe(false);
  });

  it("does not poll before the first answer arrives", () => {
    expect(runRefetchIntervalMs(undefined)).toBe(false);
  });

  it("polls the list while ANY page holds an unfinished run", () => {
    // The list is paged, and the running run sits on page one while older pages are all settled —
    // so "every page is finished" is the only safe reason to stop.
    expect(runsListRefetchIntervalMs([[finished], [running, finished]])).toBe(
      5_000,
    );
  });

  it("stops once every run on every page has finished", () => {
    expect(runsListRefetchIntervalMs([[finished], [finished]])).toBe(false);
  });

  it("does not poll an empty or unloaded list", () => {
    expect(runsListRefetchIntervalMs(undefined)).toBe(false);
    expect(runsListRefetchIntervalMs([])).toBe(false);
    expect(runsListRefetchIntervalMs([[]])).toBe(false);
  });
});

describe("inFlight — who the run is on right now, and what it is doing for each", () => {
  function runWithPending(slugs: string[], finished: string[]): RunDetail {
    return {
      stats: { expected_users: slugs.map((slug) => ({ slug })) },
      users: slugs.map((slug) => ({
        slug,
        username: slug,
        display_name: slug === "sam" ? "Samantha" : "",
        status: finished.includes(slug) ? "ok" : "pending",
      })),
      shared_rows: [],
    } as unknown as RunDetail;
  }

  it("lists each started, unfinished person with their newest line", () => {
    const people = inFlight(runWithPending(["sam", "mike", "zoe", "ann"], ["ann"]), [
      entry({ user: "sam", stage: "queued" }),
      entry({ user: "mike", stage: "queued" }),
      entry({ user: "zoe", stage: "queued" }),
      entry({ user: "sam", stage: "delivering" }),
      entry({
        user: "sam",
        stage: "delivering",
        counts: { row: "Picked", library: "TV Shows", adding: 1, removing: 0 },
      }),
      entry({ user: "mike", stage: "curating", counts: { row: "Picked" } }),
      entry({ user: "ann", stage: "delivering", counts: { row: "Picked", library: "Movies", creating: 2 } }),
    ]);
    // zoe is still queued: not started, so not "in progress"; ann has finished.
    expect(people.map((p) => [p.slug, p.name, p.entry.stage, p.entry.counts])).toEqual([
      ["mike", "mike", "curating", { row: "Picked" }],
      ["sam", "Samantha", "delivering", { row: "Picked", library: "TV Shows", adding: 1, removing: 0 }],
    ]);
  });

  it("names no shared row or library subject as a person", () => {
    expect(
      inFlight(runWithPending(["sam"], []), [
        entry({ user: "Movies", stage: "indexing" }),
        entry({ user: "shared_popular", stage: "delivering", counts: { creating: 5 } }),
      ]),
    ).toEqual([]);
  });
});

describe("startedLatest", () => {
  it("keeps each person's newest line, ignoring queued and anyone not asked about", () => {
    const latest = startedLatest(
      [
        entry({ user: "sam", stage: "queued" }),
        entry({ user: "mike", stage: "queued" }),
        entry({ user: "sam", stage: "history" }),
        entry({ user: "sam", stage: "curating" }),
        entry({ user: "Movies", stage: "indexing" }),
      ],
      new Set(["sam", "mike"]),
    );
    expect([...latest.keys()]).toEqual(["sam"]);
    expect(latest.get("sam")?.stage).toBe("curating");
  });
});

describe("friendlyError when AI names similar titles fails", () => {
  it("names the AI provider as what failed", () => {
    expect(
      friendlyError("RuntimeError: every candidate source failed, so no candidates were gathered (ai_similar: ReadTimeout: x)"),
    ).toContain("from your AI provider,");
  });
});

describe("lastRunLikeThis", () => {
  const requested = { user_ids: null, collection_ids: null, dry_run: false };
  const stats = { users_ok: 0, users_error: 0, requested };
  const current = makeRun({ id: 10, status: "running", finished_at: null, stats });
  const earlier = (id: number, day: number, patch: Partial<RunDetail> = {}) =>
    makeRun({
      id,
      began_at: `2026-08-${day}T04:00:00Z`,
      finished_at: `2026-08-${day}T04:06:00Z`,
      stats,
      ...patch,
    });

  it("picks the newest one asked for the same thing", () => {
    const runs = [earlier(1, 10), earlier(2, 12), earlier(10, 17)];

    expect(lastRunLikeThis(runs, current)?.id).toBe(2);
  });

  it("passes over itself, a dry run, another scope, another trigger and an unfinished one", () => {
    const runs = [
      earlier(10, 16),
      earlier(2, 15, { dry_run: true }),
      earlier(3, 14, { stats: { ...stats, requested: { ...requested, user_ids: [1] } } }),
      earlier(4, 13, { finished_at: null }),
      earlier(5, 12, { trigger: "schedule" }),
      earlier(6, 11, { status: "error" }),
      earlier(7, 10, { stats: { ...stats, requested: { ...requested, collection_ids: [3] } } }),
    ];

    expect(lastRunLikeThis(runs, current)).toBeUndefined();
  });
});
