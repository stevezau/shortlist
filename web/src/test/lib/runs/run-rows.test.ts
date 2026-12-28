import { describe, expect, it } from "vitest";

import {
  groupRunByRow,
  rowCounts,
  rowDisplayName,
  resolveRowName,
  rowSummary,
  deliveredRowName,
  withoutLibrary,
} from "@/lib/runs/run-rows";
import type { RunDetail, RunUserResult } from "@/lib/types";
import { makeRun, makeRunUser } from "@/test/support/run-fixtures";

/** The engine blobs have many required fields; these tests only care about the few keys the
 *  grouping reads, so they are cast rather than filled in with noise. */
const breakdown = (
  ...entries: {
    row_slug: string;
    row_title?: string;
    library_title?: string;
    library_key?: string;
    added?: string[];
  }[]
) => entries.map((entry) => ({ added: [], ...entry })) as unknown as RunUserResult["breakdown"];
const sharedRows = (...rows: Record<string, unknown>[]) =>
  rows as unknown as RunDetail["shared_rows"];

function user(overrides: Partial<RunUserResult> = {}): RunUserResult {
  return makeRunUser(overrides);
}

function run(overrides: Partial<RunDetail> = {}): RunDetail {
  return makeRun({ id: 41, ...overrides });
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

  it("drops the mark that followed a library it doesn't know", () => {
    expect(resolveRowName("{library_name}: add to your Watchlist")).toBe("Add to your Watchlist");
    expect(resolveRowName("🎬 {library_name}: add to your Watchlist")).toBe("🎬 Add to your Watchlist");
    expect(resolveRowName("{library_name}: add to your Watchlist", { library: "Trailers" })).toBe(
      "Trailers: add to your Watchlist",
    );
    expect(withoutLibrary("{library_name}: add to your Watchlist")).toBe("Add to your Watchlist");
  });

  it("drops the colon that led to a library it doesn't know", () => {
    expect(resolveRowName("☕ Al gezien: {library_name}")).toBe("☕ Al gezien");
    expect(rowDisplayName("👥 Populaire sur ce serveur : {library_name}")).toBe("👥 Populaire sur ce serveur");
    expect(withoutLibrary("☕ Al gezien: {library_name}")).toBe("☕ Al gezien");
    expect(resolveRowName("☕ Al gezien: {library_name}", { library: "Films" })).toBe("☕ Al gezien: Films");
    expect(rowDisplayName("{season_emoji} {season}: onze selectie")).toBe("Seasonal: onze selectie");
  });

  it("fills the person where the page knows who it is for", () => {
    expect(resolveRowName("{user}'s picks", { user: "Sarah" })).toBe("Sarah's picks");
    expect(resolveRowName("{user}", { user: "Sarah" })).toBe("Sarah");
    expect(resolveRowName("Next up for {user}", { user: "Sarah" })).toBe("Next up for Sarah");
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
      { slug: "because", title: "🎯 Because you watched …" },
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
    expect(rowSummary(shared, false)).toBe("Shared, in Movies");
  });

  it("counts only the people a row is for, and the rest by reason", () => {
    // The row RAN; these two just weren't built for. They stay in the list, but are not part of "N of M".
    const delivered = (row_slug: string) => breakdown({ row_slug, library_title: "Movies", added: ["Dune", "Heat"] });
    const { groups } = groupRunByRow(
      run({
        users: [
          user({ slug: "sarah", rows_considered: { picked: "due" }, breakdown: delivered("picked") }),
          user({ slug: "mike", status: "skipped", rows_considered: { picked: "muted" } }),
          user({ slug: "jess", status: "skipped", rows_considered: { picked: "not_in_audience" } }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(groups[0]!.people).toHaveLength(3);
    expect(rowCounts(groups[0]!)).toEqual({
      people: 1,
      built: 1,
      failed: 0,
      added: 2,
      leftOut: new Map([
        ["muted", 1],
        ["not_in_audience", 1],
      ]),
    });
    expect(rowSummary(groups[0]!, false)).toBe("1 person, in Movies");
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
      { slug: "because", title: "🎯 Because you watched …", outOfSeason: true },
    ]);
  });

  it("counts a failed person as failed, not built", () => {
    const { groups } = groupRunByRow(
      run({
        users: [
          user({ slug: "sarah", rows_considered: { picked: "due" }, breakdown: breakdown({ row_slug: "picked" }) }),
          user({ slug: "mike", status: "error", error: "TMDB 401", rows_considered: { picked: "due" } }),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(rowCounts(groups[0]!)).toMatchObject({ people: 2, built: 1, failed: 1 });
    expect(rowSummary(groups[0]!, false)).toBe("1 of 2 people");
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
    expect(rowSummary(groups[0]!, true)).toBe("Waiting to start");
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
    expect(rowSummary(groups[0]!, true)).toBe("Waiting to start");
    expect(rowSummary(groups[1]!, true)).toBe("Shared, builds after everyone’s own rows");
    expect(rowSummary(groups[1]!, false)).toBe("Shared, not built");
  });

  it("says how many it has built for so far, with no total while people are still to come", () => {
    const { groups } = groupRunByRow(
      run({
        users: [
          user({
            slug: "sarah",
            rows_considered: { picked: "due" },
            breakdown: breakdown({ row_slug: "picked", library_title: "Movies" }),
          }),
          waiting("mike"),
          waiting("jess"),
        ],
        stats: {
          expected_rows: [{ slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" }],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups[0]!.pending).toBe(2);
    expect(rowSummary(groups[0]!, true)).toBe("Built for 1 person so far, in Movies");
  });

  it("does not call a row that has only failed so far 'waiting to start'", () => {
    const { groups } = groupRunByRow(
      run({
        users: [
          user({ slug: "sarah", status: "error", error: "Write failed", rows_considered: { picked: "due" } }),
          waiting("mike"),
        ],
      }),
      CONFIG_NAMES,
    );

    expect(rowSummary(groups[0]!, true)).toBe("Not built for anyone yet");
  });
});

describe("people are visible before they finish", () => {
  it("lists everyone as pending on a queued run, so the row is never empty", () => {
    // The complaint this fixes: a queued or mid-run row opened onto "0 succeeded" and an empty
    // list. A run records who it will build for when it is QUEUED, so the people are known long
    // before any of them report.
    const { groups } = groupRunByRow(
      run({
        users: [waiting("a", "Sarah"), waiting("b", "Mike")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
          ],
          expected_users: [
            { slug: "a", username: "a", display_name: "Sarah" },
            { slug: "b", username: "b", display_name: "Mike" },
          ],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    expect(groups[0]!.people.map((p) => p.result.display_name)).toEqual([
      "Sarah",
      "Mike",
    ]);
    expect(groups[0]!.people.every((p) => p.result.status === "pending")).toBe(
      true,
    );
    expect(groups[0]!.pending).toBe(2);
  });

  it("replaces a person's pending entry with their real result as it lands", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ slug: "a", rows_considered: { picked: "due" } }), waiting("b", "Mike")],
        stats: {
          expected_rows: [
            { slug: "picked", title: CONFIG_NAMES.picked, build: "per_person" },
          ],
          expected_users: [
            { slug: "a", username: "a", display_name: "Sarah" },
            { slug: "b", username: "b", display_name: "Mike" },
          ],
        },
      } as unknown as Partial<RunDetail>),
      CONFIG_NAMES,
    );

    // Sarah reported; Mike is still waiting. Nobody appears twice.
    expect(groups[0]!.people.map((p) => p.result.slug)).toEqual(["a", "b"]);
    expect(groups[0]!.pending).toBe(1);
  });
});

describe("a row's name without its library", () => {
  it("drops the placeholder and capitalises what is left", () => {
    expect(withoutLibrary(CONFIG_NAMES.picked)).toBe("✨ Picked for You");
    expect(withoutLibrary("{library_name} you asked for")).toBe("You asked for");
  });

  it("leaves a leading placeholder exactly as written, so it can still be put into words", () => {
    expect(withoutLibrary("{user}'s picks")).toBe("{user}'s picks");
    expect(withoutLibrary("✨ {user}'s {library_name} picks")).toBe("✨ {user}'s picks");
  });

  it("takes the library back out of a delivered name only where the template put it there", () => {
    const entry = { row_title: "TV Shows you asked for", library_title: "TV Shows" };
    expect(deliveredRowName(entry, "{library_name} you asked for")).toBe("You asked for");
    expect(deliveredRowName(entry, "TV Shows you asked for")).toBe("TV Shows you asked for");
    expect(
      deliveredRowName({ row_title: "☕ Al gezien: Films", library_title: "Films" }, "☕ Al gezien: {library_name}"),
    ).toBe("☕ Al gezien");
    expect(deliveredRowName({ row_title: "Movies", library_title: "Movies" }, "{library_name}")).toBe("Movies");
  });
});

describe("a themed or seasonal row", () => {
  const themed = { themed: "{theme_emoji} {theme}", seasonal: "{season} picks" };
  const titlesFor = (...delivered: [string, string][]) =>
    groupRunByRow(
      run({
        users: delivered.map(([slug, row_title]) =>
          user({
            slug,
            rows_considered: { themed: "due", seasonal: "due" },
            breakdown: row_title
              ? breakdown({ row_slug: "themed", row_title }, { row_slug: "seasonal", row_title })
              : [],
          }),
        ),
      }),
      themed,
    ).groups.map((g) => g.title);

  it("is named by what was delivered when everyone got the same name", () => {
    expect(titlesFor(["sarah", "Space Westerns"], ["mike", "Space Westerns"])).toEqual([
      "Space Westerns",
      "Space Westerns",
    ]);
  });

  it("names a shared seasonal row by what was delivered", () => {
    const [group] = groupRunByRow(
      run({
        shared_rows: [
          {
            collection_slug: "seasonal",
            breakdown: breakdown({ row_slug: "seasonal", row_title: "Halloween picks" }),
            picks: [],
          },
        ] as unknown as RunDetail["shared_rows"],
      }),
      themed,
    ).groups;

    expect(group).toMatchObject({ title: "Halloween picks", template: "{season} picks" });
  });

  it("keeps a stand-in name when people got different names, or nothing yet", () => {
    expect(titlesFor(["sarah", "Space Westerns"], ["mike", "Heists"])).toEqual(["AI row", "Seasonal picks"]);
    expect(titlesFor(["sarah", ""])).toEqual(["AI row", "Seasonal picks"]);
  });
});

describe("the order of a run's rows", () => {
  const shared = (slug: string) => ({ collection_slug: slug, row_title: "x", breakdown: [], picks: [] });

  it("follows the owner's order, with shared rows last", () => {
    const { groups } = groupRunByRow(
      run({
        users: [user({ rows_considered: { picked: "due", unlisted: "due", because: "due" } })],
        shared_rows: sharedRows(shared("popular")),
      }),
      // Deliberately not alphabetical, and with the shared row first.
      { popular: CONFIG_NAMES.popular, picked: CONFIG_NAMES.picked, because: CONFIG_NAMES.because },
    );

    expect(groups.map((g) => g.slug)).toEqual(["picked", "because", "unlisted", "popular"]);
  });

  it("lists a shared row once when the run both expected and reported it", () => {
    const { groups } = groupRunByRow(
      run({
        finished_at: null,
        shared_rows: sharedRows(shared("popular")),
        stats: {
          users_ok: 0,
          users_error: 0,
          expected_rows: [{ slug: "popular", title: CONFIG_NAMES.popular, build: "shared" }],
        } as unknown as RunDetail["stats"],
      }),
      CONFIG_NAMES,
    );

    expect(groups.map((g) => g.slug)).toEqual(["popular"]);
    expect(groups[0]!.shared).not.toBeNull();
  });
});
