import { describe, expect, it } from "vitest";

import {
  groupRunByRow,
  rowCounts,
  rowDisplayName,
  resolveRowName,
  rowSummary,
  rowTimeMs,
} from "@/lib/run-rows";
import type { RunDetail, RunUserResult } from "@/lib/types";

/** The engine blobs have many required fields; these tests only care about the few keys the
 *  grouping reads, so they are cast rather than filled in with noise. */
const breakdown = (
  ...entries: {
    row_slug: string;
    row_title?: string;
    library_title?: string;
    library_key?: string;
  }[]
) => entries as unknown as RunUserResult["breakdown"];
const sharedRows = (...rows: Record<string, unknown>[]) =>
  rows as unknown as RunDetail["shared_rows"];

function user(overrides: Partial<RunUserResult> = {}): RunUserResult {
  return {
    username: "sarah",
    display_name: "Sarah",
    slug: "sarah",
    status: "ok",
    error: null,
    reason: null,
    duration_ms: 100,
    llm_tokens: 0,
    llm_tokens_by_step: {},
    exa_searches: 0,
    diff: {},
    picks: [],
    breakdown: [],
    has_trace: false,
    rows_considered: {},
    cost: null,
    ...overrides,
  } as RunUserResult;
}

function run(overrides: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 41,
    trigger: "manual",
    status: "ok",
    started_at: "2026-08-13T06:43:00Z",
    finished_at: "2026-08-13T07:13:00Z",
    dry_run: false,
    stats: {},
    error: null,
    promotion_blockers: [],
    users: [],
    shared_rows: [],
    ...overrides,
  } as RunDetail;
}

const CONFIG_NAMES = {
  picked: "✨ {library_name} Picked for You",
  because: "🎯 Because you watched {top_seed}",
  popular: "👥 Popular {library_name} on Home Server",
};

describe("rowDisplayName", () => {
  it("strips the template placeholders a row is configured with", () => {
    // A row that delivered nothing has no rendered title anywhere, so the raw template leaked onto
    // the page as "✨ {library_name} Picked for You".
    expect(rowDisplayName(CONFIG_NAMES.picked)).toBe("✨ Picked for You");
    expect(rowDisplayName(CONFIG_NAMES.because)).toBe("🎯 Because you watched");
    expect(rowDisplayName(CONFIG_NAMES.popular)).toBe("👥 Popular on Home Server");
  });
});

describe("rowDisplayName with season, theme and the owner's own braces", () => {
  it("never leaves an AI or seasonal row's name blank", () => {
    expect(rowDisplayName("{theme_emoji} {theme}")).toBe("AI row");
    expect(rowDisplayName("{season_emoji} {season} picks")).toBe("Seasonal picks");
    expect(resolveRowName("{season_emoji} {season} picks")).toBe("Seasonal picks");
  });

  it("keeps braces that are not one of the engine's placeholders", () => {
    expect(rowDisplayName("Best of {genre}")).toBe("Best of {genre}");
  });
});

describe("resolveRowName", () => {
  it("fills the library and the lead seed where they are known", () => {
    expect(resolveRowName(CONFIG_NAMES.picked, { library: "Movies" })).toBe("✨ Movies Picked for You");
    expect(resolveRowName(CONFIG_NAMES.because, { topSeed: "Fargo" })).toBe("🎯 Because you watched Fargo");
  });

  it("falls back to plain words, never braces, where no value exists yet", () => {
    expect(resolveRowName(CONFIG_NAMES.because)).toBe("🎯 Because you watched …");
    expect(resolveRowName("☕ {library_name} you've already seen")).toBe("☕ You've already seen");
    expect(resolveRowName(CONFIG_NAMES.popular)).toBe("👥 Popular on Home Server");
    expect(resolveRowName("{user}'s picks")).not.toContain("{");
  });

  it("fills the person where the page knows who it is for", () => {
    expect(resolveRowName("{user}'s picks", { user: "Sam" })).toBe("Sam's picks");
    expect(resolveRowName("{user}", { user: "Sam" })).toBe("Sam");
    expect(resolveRowName("Next up for {user}", { user: "Sam" })).toBe("Next up for Sam");
  });

  it("never leaves a stray possessive when the person is unknown but named generically", () => {
    expect(resolveRowName("{user}'s picks", { user: "each person" })).toBe("Each person's picks");
  });
});

describe("groupRunByRow", () => {
  it("keeps one row's picks out of a row the person was due for and did not get", () => {
    const picks = [{ title: "Sicario" }] as unknown as RunUserResult["picks"];
    const { groups } = groupRunByRow(
      run({
        users: [
          user({
            picks,
            breakdown: breakdown({ row_slug: "picked" }),
            rows_considered: { picked: "due", because: "due" },
          }),
        ],
      }),
      CONFIG_NAMES,
    );
    const picksUnder = (slug: string) => groups.find((g) => g.slug === slug)?.people[0]?.result.picks;

    expect(picksUnder("picked")).toEqual(picks);
    expect(picksUnder("because")).toEqual([]);
  });

  it("shows only the rows the run actually ran", () => {
    // Live run 41: one row selected. The engine scoped correctly, but listing every row that merely
    // EXISTS made a scoped run look like it had touched rows the operator never selected.
    const { groups, notInRun } = groupRunByRow(
      run({
        users: [
          user({
            rows_considered: { picked: "due", because: "not_due" },
            breakdown: breakdown({
              row_slug: "picked",
              library_title: "Movies",
              library_key: "1",
            }),
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.title)).toEqual(["✨ Picked for You"]);
    expect(notInRun).toEqual([
      { slug: "because", title: "🎯 Because you watched" },
    ]);
  });

  it("names a multi-library row once and lists its libraries separately", () => {
    // The bug that made Movies look like it never ran: `picked` delivered BOTH libraries, and
    // taking the row's name from a delivered title kept whichever arrived last.
    const { groups } = groupRunByRow(
      run({
        users: [
          user({
            rows_considered: { picked: "due" },
            breakdown: breakdown(
              {
                row_slug: "picked",
                row_title: "✨ Movies Picked for You",
                library_title: "Movies",
                library_key: "1",
              },
              {
                row_slug: "picked",
                row_title: "✨ TV Shows Picked for You",
                library_title: "TV Shows",
                library_key: "2",
              },
            ),
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(groups[0]!.title).toBe("✨ Picked for You");
    expect(groups[0]!.libraries).toEqual(["Movies", "TV Shows"]);
  });

  it("gives each person the slice of the row that is theirs", () => {
    // The regression this view was meant to fix: you could see WHO ran but never what they got.
    const { groups } = groupRunByRow(
      run({
        users: [
          user({
            rows_considered: { picked: "due", other: "due" },
            breakdown: breakdown(
              { row_slug: "picked", library_title: "Movies", library_key: "1" },
              { row_slug: "other", library_title: "Movies", library_key: "1" },
            ),
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    const picked = groups.find((g) => g.slug === "picked")!;
    expect(picked.people[0]!.result.breakdown).toHaveLength(1);
    expect(picked.people[0]!.result.breakdown[0]!.row_slug).toBe("picked");
  });

  it("carries a shared row alongside the people, never among them", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ rows_considered: { picked: "due" } })],
        shared_rows: sharedRows({
          collection_slug: "popular",
          row_title: "👥 Popular Movies on Home Server",
          status: "ok",
          error: null,
          reason: null,
          duration_ms: 64000,
          llm_tokens: 0,
          llm_tokens_by_step: {},
          exa_searches: 0,
          diff: { added: ["Dune"], removed: ["Old"] },
          picks: [{ rank: 1, title: "Dune" }],
          breakdown: [{ library_title: "Movies", library_key: "1" }],
          has_trace: true,
        }),
      }),
      CONFIG_NAMES,
    );

    const shared = groups.find((g) => g.kind === "shared")!;
    expect(shared.title).toBe("👥 Popular on Home Server");
    expect(shared.libraries).toEqual(["Movies"]);
    expect(shared.people).toEqual([]);
    expect(rowSummary(shared)).toBe("1 pick · +1 −1");
  });

  it("keeps a muted or out-of-audience person under the row, with the reason", () => {
    // The row RAN; these two just weren't built for. Dropping them would hide people the operator
    // is looking for; showing them without the reason is the wall of unexplained "skipped".
    const { groups } = groupRunByRow(
      run({
        users: [
          user({ slug: "a", rows_considered: { picked: "due" } }),
          user({
            slug: "b",
            status: "skipped",
            rows_considered: { picked: "muted" },
          }),
          user({
            slug: "c",
            status: "skipped",
            rows_considered: { picked: "not_in_audience" },
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(rowCounts(groups[0]!)).toMatchObject({
      people: 3,
      built: 1,
      muted: 1,
      notInAudience: 1,
    });
    expect(rowSummary(groups[0]!)).toBe(
      "1 of 3 built · 1 muted · 1 not in the audience",
    );
  });

  it("marks a row that sat out the run because it is out of season", () => {
    // Between seasons a seasonal row builds nothing for anyone, on purpose. Listed only as "wasn't in
    // this run" it reads like a row the run forgot.
    const { groups, notInRun } = groupRunByRow(
      run({
        users: [
          user({ slug: "a", rows_considered: { picked: "due", because: "out_of_season" } }),
          user({ slug: "b", rows_considered: { picked: "due", because: "out_of_season" } }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.slug)).toEqual(["picked"]);
    expect(notInRun).toEqual([
      { slug: "because", title: "🎯 Because you watched", outOfSeason: true },
    ]);
  });

  it("counts a failed person as failed, not built", () => {
    const { groups } = groupRunByRow(
      run({
        users: [
          user({ slug: "a", rows_considered: { picked: "due" } }),
          user({
            slug: "b",
            status: "error",
            error: "TMDB 401",
            rows_considered: { picked: "due" },
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(rowSummary(groups[0]!)).toBe("1 of 2 built · 1 failed");
    expect(groups[0]!.people[1]!.result.error).toBe("TMDB 401");
  });

  it("still places a legacy run's rows from what it delivered", () => {
    // A run recorded before `rows_considered` existed has `{}`, so scope has to come from the
    // deliveries. It must not vanish from the page.
    const { groups, notInRun } = groupRunByRow(
      run({
        users: [
          user({
            rows_considered: {},
            breakdown: breakdown({
              row_slug: "picked",
              row_title: "✨ Movies Picked for You",
              library_title: "Movies",
              library_key: "1",
            }),
          }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.title)).toEqual(["✨ Picked for You"]);
    expect(notInRun).toEqual([]);
  });
});

describe("per-row cost", () => {
  it("gives each row its own duration instead of the person's whole-run total", () => {
    const detail = run({
      users: [
        user({
          slug: "alex",
          duration_ms: 442000,
          rows_considered: {
            "picked-for-you": "due",
            "because-you-watched": "due",
          },
          breakdown: breakdown(
            {
              row_slug: "picked-for-you",
              library_key: "1",
              library_title: "Movies",
            },
            {
              row_slug: "because-you-watched",
              library_key: "1",
              library_title: "Movies",
            },
          ),
          cost: {
            setup_ms: 421000,
            rows: {
              "picked-for-you": { duration_ms: 12040, blocked_ms: 310 },
              "because-you-watched": { duration_ms: 9120, blocked_ms: 880 },
            },
            pools: [
              {
                label: "movie · tmdb, llm_web",
                tokens: 15917,
                exa_searches: 3,
                duration_ms: 398000,
                rows: ["picked-for-you", "because-you-watched"],
              },
            ],
          },
        }),
      ],
    });
    const { groups } = groupRunByRow(detail);
    const picked = groups.find((g) => g.slug === "picked-for-you")!;
    const because = groups.find((g) => g.slug === "because-you-watched")!;
    expect(picked.people[0]!.cost?.duration_ms).toBe(12040);
    expect(because.people[0]!.cost?.duration_ms).toBe(9120);
  });

  it("reports null cost for a legacy run rather than zero", () => {
    const detail = run({
      users: [
        user({
          slug: "alex",
          cost: null,
          rows_considered: { "picked-for-you": "due" },
        }),
      ],
    });
    const { groups } = groupRunByRow(detail);
    expect(groups[0]!.people[0]!.cost).toBeNull();
  });
});

describe("row progress wording", () => {
  it("counts PEOPLE in the building line, since a person's rows all land together", () => {
    const group = {
      kind: "per_person",
      pending: 42,
      people: new Array(46).fill(null).map(() => ({})),
    } as never;
    expect(rowSummary(group)).toBe("4 of 46 people done");
  });
});

/** The entry the API sends for someone the run has not reached yet. */
function waiting(slug: string, display_name = slug) {
  return user({ slug, display_name, username: slug, status: "pending", breakdown: [], picks: [] });
}

describe("a run that is still going", () => {
  it("lists a row that is out of season as not run, while the run is still going", () => {
    const { groups, notInRun } = groupRunByRow(
      run({
        users: [
          user({ slug: "a", rows_considered: { picked: "due", because: "out_of_season" }, breakdown: [] }),
          // A muted or out-of-audience person is reported as that, ahead of the season.
          user({ slug: "b", rows_considered: { picked: "due", because: "muted" }, breakdown: [] }),
          waiting("c"),
        ],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
            { slug: "because", title: CONFIG_NAMES.because, build: "per_person" },
          ],
          expected_users: [{ slug: "a" }, { slug: "b" }, { slug: "c" }],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.slug)).toEqual(["picked"]);
    expect(notInRun).toEqual([expect.objectContaining({ slug: "because", outOfSeason: true })]);
  });

  it("keeps someone who finished before the first audience member on a small row", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ slug: "a", rows_considered: { picked: "not_in_audience" }, breakdown: [] }), waiting("b")],
        stats: {
          expected_rows: [{ slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" }],
          expected_users: [{ slug: "a" }, { slug: "b" }],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups[0]!.people.map((p) => [p.result.slug, p.decision])).toEqual([
      ["a", "not_in_audience"],
      ["b", null],
    ]);
    expect(rowSummary(groups[0]!)).toBe("1 of 2 people done");
  });

  it("draws every row the run said it would build, before anyone has finished", () => {
    // The blocker this fixes: scope only exists in `rows_considered`, which lands per user AS EACH
    // COMPLETES — so before the first person finished there was nothing to draw and the page said
    // "this run built no rows" about a run seconds old.
    const { groups } = groupRunByRow(
      run({
        users: [waiting("a"), waiting("b"), waiting("c")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
            { slug: "popular", title: CONFIG_NAMES.popular, build: "shared" },
          ],
          expected_users: [{ slug: "a" }, { slug: "b" }, { slug: "c" }],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.title)).toEqual([
      "✨ Picked for You",
      "👥 Popular on Home Server",
    ]);
    // Nobody done yet, so all three are still to come.
    expect(groups[0]!.pending).toBe(3);
    expect(rowSummary(groups[0]!)).toBe("0 of 3 people done");
  });

  it("counts down as people finish, then reports the finished summary", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ slug: "a", rows_considered: { picked: "due" } }), waiting("b"), waiting("c")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
          ],
          expected_users: [{ slug: "a" }, { slug: "b" }, { slug: "c" }],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(rowSummary(groups[0]!)).toBe("1 of 3 people done");
  });
});

describe("people are visible before they finish", () => {
  it("lists everyone as pending on a queued run, so the row is never empty", () => {
    // The complaint this fixes: a queued or mid-run row opened onto "0 succeeded" and an empty
    // list. A run records who it will build for when it is QUEUED, so the people are known long
    // before any of them report.
    const { groups } = groupRunByRow(
      run({
        users: [waiting("a", "Alex"), waiting("b", "Bea")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
          ],
          expected_users: [
            { slug: "a", username: "a", display_name: "Alex" },
            { slug: "b", username: "b", display_name: "Bea" },
          ],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups[0]!.people.map((p) => p.result.display_name)).toEqual([
      "Alex",
      "Bea",
    ]);
    expect(groups[0]!.people.every((p) => p.result.status === "pending")).toBe(
      true,
    );
    expect(rowSummary(groups[0]!)).toBe("0 of 2 people done");
  });

  it("replaces a person's pending entry with their real result as it lands", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ slug: "a", rows_considered: { picked: "due" } }), waiting("b", "Bea")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
          ],
          expected_users: [
            { slug: "a", username: "a", display_name: "Alex" },
            { slug: "b", username: "b", display_name: "Bea" },
          ],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    // Alex reported; Bea is still waiting. Nobody appears twice.
    expect(groups[0]!.people).toHaveLength(2);
    expect(rowSummary(groups[0]!)).toBe("1 of 2 people done");
  });
});

describe("rowTimeMs — every row card states its time, not only a shared one", () => {
  const person = (cost: { duration_ms: number; blocked_ms: number } | null, built: boolean | null = true) =>
    ({ cost, built }) as never;

  it("adds up each person's own work on a per-person row, leaving out time spent waiting on others", () => {
    const group = {
      kind: "per_person",
      pending: 0,
      shared: null,
      people: [person({ duration_ms: 12000, blocked_ms: 2000 }), person({ duration_ms: 5000, blocked_ms: 0 })],
    } as never;
    expect(rowTimeMs(group)).toBe(15000);
  });

  it("does not count a person the row was never built for", () => {
    const group = {
      kind: "per_person",
      pending: 0,
      shared: null,
      people: [person({ duration_ms: 12000, blocked_ms: 0 }), person({ duration_ms: 40, blocked_ms: 0 }, false)],
    } as never;
    expect(rowTimeMs(group)).toBe(12000);
  });

  it("says nothing while people are still pending — a partial sum would read as the row's time", () => {
    const group = {
      kind: "per_person",
      pending: 1,
      shared: null,
      people: [person({ duration_ms: 12000, blocked_ms: 0 }), person(null)],
    } as never;
    expect(rowTimeMs(group)).toBeNull();
  });

  it("says nothing on a legacy run that never measured a row", () => {
    const group = { kind: "per_person", pending: 0, shared: null, people: [person(null, null)] } as never;
    expect(rowTimeMs(group)).toBeNull();
  });

  it("uses a shared row's own build time", () => {
    const group = { kind: "shared", pending: 0, people: [], shared: { duration_ms: 570 } } as never;
    expect(rowTimeMs(group)).toBe(570);
  });
});
