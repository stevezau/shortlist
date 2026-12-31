import { describe, expect, it } from "vitest";

import { groupPeople, liveCounts, livePeople, missedRows, personRows } from "@/lib/runs/run-people";
import { groupRunByRow } from "@/lib/runs/run-rows";
import type { RunLogEntry, RunUserResult } from "@/lib/types";
import { makeEntry, makeRun, person } from "@/test/support/run-fixtures";

const headings = (groups: ReturnType<typeof groupPeople>) =>
  groups.map((group) => [group.label, group.people.map((one) => one.slug)]);

describe("groupPeople", () => {
  const everyone = [
    person("zoe"),
    person("waiting", { status: "pending" }),
    person("busy", { status: "pending" }),
    person("skip", { status: "skipped" }),
    person("bad", { status: "error", error: "Write failed" }),
    person("Amy"),
  ];
  const live = new Map([["busy", {} as RunLogEntry]]);

  it("puts failures first, then who is being worked on, and sorts each by name", () => {
    expect(headings(groupPeople(everyone, live))).toEqual([
      ["Failed", ["bad"]],
      ["Working now", ["busy"]],
      ["Done", ["Amy", "zoe"]],
      ["Skipped", ["skip"]],
      ["Waiting", ["waiting"]],
    ]);
  });

  it("calls the unfinished 'Not reached' once the run is over", () => {
    expect(headings(groupPeople([person("jess", { status: "pending" })], undefined))).toEqual([
      ["Not reached", ["jess"]],
    ]);
  });
});

describe("personRows", () => {
  const titles = { because: "Because you watched {top_seed}", picked: "{library_name} picks" };
  const result = person("sarah", {
    breakdown: [
      makeEntry({ row_slug: "because", row_title: "Because you watched Fargo" }),
      makeEntry({ row_slug: "picked", row_title: "Movies picks" }),
      makeEntry({ row_slug: "because", row_title: "Because you watched Severance", library_key: "2" }),
    ],
  });
  const { groups } = groupRunByRow(makeRun({ users: [result] }), titles);

  it("gives one row per slug, in the order built, named for the library on screen", () => {
    expect(personRows(result, groups, "2").map((row) => [row.name, row.entries.length])).toEqual([
      ["Because you watched Severance", 2],
      ["Picks", 1],
    ]);
    expect(personRows(result, groups, null)[0]!.name).toBe("Because you watched Fargo");
  });
});

describe("personRows of a themed row", () => {
  const titles = { themed: "{library_name} {theme}" };
  const result = person("sarah", {
    breakdown: [
      makeEntry({ row_slug: "themed", row_title: "Movies Heist Week" }),
      makeEntry({ row_slug: "themed", row_title: "TV Shows Heist Week", library_key: "2", library_title: "TV Shows" }),
    ],
  });
  const { groups } = groupRunByRow(makeRun({ users: [result] }), titles);

  it("names it without the library its template put there, as the Rows tab does", () => {
    expect(groups[0]!.title).toBe("Heist Week");
    expect(personRows(result, groups, "2").map((row) => row.name)).toEqual(["Heist Week"]);
  });
});

describe("missedRows", () => {
  const titles = { a: "Alpha", b: "Bravo", c: "Charlie", d: "Delta", e: "Echo" };
  const considered = { a: "not_in_audience", b: "muted", c: "not_due", d: "out_of_season", e: "due" };
  const missed = (result: RunUserResult) => {
    // Someone else was due for every row, so that each is part of the run.
    const other = person("mike", { rows_considered: { a: "due", b: "due", c: "due", d: "due", e: "due" } });
    return missedRows(result, groupRunByRow(makeRun({ users: [result, other] }), titles).groups);
  };

  it("gives a sentence for each reason, naming the rows", () => {
    const { text, decisions } = missed(
      person("sarah", { rows_considered: considered, cost: { setup_ms: 0, rows: {}, pools: [] } }),
    );

    for (const sentence of [
      "Not in the audience for Alpha.",
      "Muted for them: Bravo.",
      "Not due: Charlie.",
      "Out of season: Delta.",
      "Not built: Echo.",
    ]) {
      expect(text).toContain(sentence);
    }
    expect(decisions.size).toBe(5);
  });

  it("says a row was left alone because its title sources can't be used, beside rows they got", () => {
    const { text, decisions } = missed(person("sarah", { rows_considered: { a: "due", b: "sources_unusable" } }));

    expect(text).toBe("Left as it was, because none of its sources can be used: Bravo.");
    expect(decisions.has("sources_unusable")).toBe(true);
  });

  it("only calls a due row not built when the run measured each row", () => {
    const { text, decisions } = missed(person("sarah", { rows_considered: considered, cost: null }));

    expect(text).toContain("Muted for them");
    expect(text).not.toContain("Not built");
    expect(decisions.has("due")).toBe(false);
  });

  it("says nothing of a row they got", () => {
    const { text } = missed(
      person("sarah", {
        rows_considered: { a: "due" },
        breakdown: [makeEntry({ row_slug: "a" })],
        // Measured, so only the row they got keeps it from being called not built.
        cost: { setup_ms: 0, rows: {}, pools: [] },
      }),
    );

    expect(text).toBe("");
  });
});

describe("liveCounts", () => {
  const slugs = ["sarah", "mike", "jess", "amy", "zoe"];
  const run = makeRun({
    finished_at: null,
    stats: { users_ok: 0, users_error: 0, expected_users: slugs.map((slug) => ({ slug })) } as never,
    users: [
      person("sarah", { breakdown: [makeEntry({ added: ["Heat", "Dune"] })] }),
      person("mike", { status: "error", error: "Write failed" }),
      person("jess", { status: "pending" }),
      person("amy", { status: "pending" }),
      person("zoe", { status: "skipped" }),
    ],
  });
  const started = (user: string) => ({ user, stage: "history", counts: {} }) as RunLogEntry;

  it("counts people as the list's headings do, and the new titles", () => {
    expect(liveCounts(run, [started("jess")])).toEqual({
      done: 1,
      working: 1,
      waiting: 1,
      failed: 1,
      skipped: 1,
      total: 5,
      added: 2,
    });
  });

  it("matches the headings the list shows", () => {
    const headings = groupPeople(run.users, livePeople(run, [started("jess")]));

    expect(headings.find((group) => group.label === "Done")?.people).toHaveLength(
      liveCounts(run, [started("jess")])!.done,
    );
  });

  it("is null without a roster", () => {
    expect(liveCounts(makeRun(), [started("jess")])).toBeNull();
  });
});
