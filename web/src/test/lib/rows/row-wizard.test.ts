import { describe, expect, it } from "vitest";

import {
  blockedReason,
  defaultWho,
  existingRow,
  foundLine,
  pickedRow,
  planRows,
  previewIds,
  previewPeople,
  rowResult,
  type PlanInput,
  type PreparedRow,
} from "@/lib/rows/row-wizard";
import type { Collection, User } from "@/lib/types";
import { DEFAULT_ROW, dryRun, titlesEntry, wizardFacts, wizardUser } from "@/test/support/wizard-fixtures";

const TODAY = new Date(2026, 11, 28);

const plan = (over: Partial<PlanInput> = {}) =>
  planRows({
    facts: wizardFacts(),
    answers: {},
    rows: [DEFAULT_ROW],
    globalMaxSeeds: 10,
    pickedName: "✨ {library_name} Picked for You",
    language: "en",
    today: TODAY,
    ...over,
  });

const ids = (over: Partial<PlanInput> = {}) => plan(over).rows.map((row) => row.id);
const row = (id: string, over: Partial<PlanInput> = {}) => plan(over).rows.find((one) => one.id === id);
const has = (patch: object) =>
  ({ id: 9, slug: "other", name: "Other", build: "per_person", enabled: true, seasons: [], ...patch }) as unknown as Collection;

describe("who uses the server", () => {
  it("is solo for one person, home when half are in the Plex Home, else friends", () => {
    expect(defaultWho(wizardFacts({ people: 1 }))).toBe("solo");
    expect(defaultWho(wizardFacts({ people: 0 }))).toBe("solo");
    expect(defaultWho(wizardFacts({ people: 4, home_people: 2 }))).toBe("home");
    expect(defaultWho(wizardFacts({ people: 5, home_people: 2 }))).toBe("friends");
  });
});

describe("the default rows", () => {
  it("lists them in order, leaving saved and shows unticked", () => {
    expect(ids()).toEqual(["picked", "because-you-watched", "popular-here", "seasonal", "ai-agent"]);
  });

  it("swaps Popular for Watch it again for one person", () => {
    expect(ids({ answers: { who: "solo" } })).toEqual([
      "picked",
      "because-you-watched",
      "seasonal",
      "seen-it-already",
      "ai-agent",
    ]);
  });

  it("adds what is ticked in the listed order", () => {
    expect(ids({ answers: { ticks: { shows: true, saved: true, old: true } } })).toEqual([
      "picked",
      "because-you-watched",
      "popular-here",
      "seasonal",
      "more-tv",
      "from-your-watchlist",
      "seen-it-already",
      "ai-agent",
    ]);
  });
});

describe("goals that can't work", () => {
  it.each([
    ["all", { watched_by_two: 4 }, "Too few titles have been watched by more than one person."],
    ["saved", { watchlists: 0 }, "Shortlist found no titles on anyone’s Plex Watchlist."],
    ["talk", { ai: false }, "It needs an AI provider."],
    ["shows", { shows: 0 }, "You have no shows."],
    ["like", { films: 0 }, "You have no films."],
    ["season", { films: 0 }, "You have no films."],
  ] as const)("says why %s is not suggested", (goal, facts, why) => {
    const made = plan({ facts: wizardFacts(facts), answers: { ticks: { [goal]: true } } });
    expect(made.notSuggested).toContainEqual(expect.objectContaining({ goal, why }));
    expect(made.ticks.map((tick) => tick.goal)).not.toContain(goal);
  });

  it("needs two people for what everyone is watching", () => {
    expect(blockedReason("all", "solo", wizardFacts())).toBe("It needs at least two people.");
  });

  it("offers every goal when a fact couldn't be told", () => {
    const facts = wizardFacts({ films: null, shows: null, watched_by_two: null, watchlists: null });
    expect(plan({ facts }).notSuggested).toEqual([]);
  });
});

describe("row reasons", () => {
  it("uses the facts, and plain words without them", () => {
    const saved = { rows: [DEFAULT_ROW], answers: { ticks: { saved: true } } };
    expect(row("popular-here")?.why).toBe("What several people watched this month.");
    expect(row("from-your-watchlist", saved)?.why).toBe("43 people have a Plex Watchlist.");
    expect(row("from-your-watchlist", { ...saved, facts: wizardFacts({ watchlists: null }) })?.why).toBe(
      "Titles on each person’s Plex Watchlist that you already have.",
    );
  });

  it("says when the season starts, or that it is on", () => {
    expect(row("seasonal")?.why).toMatch(/^Next is Valentine's Day, from .*15.*\. Hidden between seasons\.$/);
    expect(row("seasonal", { today: new Date(2027, 0, 15) })?.why).toBe(
      "Valentine's Day is on now. Hidden between seasons.",
    );
    expect(row("seasonal", { facts: wizardFacts({ next_season: null }) })?.why).toBe("Hidden between seasons.");
    // A row they have follows its own seasons, not the template's.
    const season = { slug: "new-year", emoji: "🎆", name: "New Year's Eve", starts: "2026-12-27", ends: "2027-01-01" };
    const theirs = has({ seasons: ["new-year"], season_status: { showing: season, next: null } });
    expect(row("seasonal", { rows: [theirs] })?.why).toMatch(/^Showing 🎆 New Year's Eve until .*1.*\.$/);
  });

  it("leaves unknown facts out of the line about the server", () => {
    const facts = wizardFacts({ films: null, shows: null, watched_by_two: null, watchlists: null, ai: false });
    expect(foundLine(facts)).toBe("We found 48 people.");
    expect(foundLine(wizardFacts({ watchlists: 0 }))).not.toContain("Watchlist");
    expect(foundLine(wizardFacts({ watched_by_two: 0 }))).not.toContain("more than one person");
    expect(foundLine(wizardFacts())).toContain("We found 48 people, 9,900 films and 4,500 shows.");
  });
});

describe("row bodies", () => {
  it("needs only two watchers for Popular on a small or quiet server, and renames it for a household", () => {
    expect(row("popular-here")?.body?.min_watchers).toBe(3);
    expect(row("popular-here", { facts: wizardFacts({ watched_by_three: 4 }) })?.body?.min_watchers).toBe(2);
    const household = row("popular-here", { facts: wizardFacts({ people: 4, home_people: 4 }) });
    expect(household?.body?.min_watchers).toBe(2);
    expect(household?.body?.name).toBe("👥 {library_name} we've been watching");
    const danish = { language: "da", facts: wizardFacts({ people: 4, home_people: 4 }) };
    expect(row("popular-here", danish)?.body?.name).toBe("👥 {library_name} vi har set på det seneste");
    expect(row("because-you-watched", danish)?.body?.name).toBe("🎯 Fordi du så {top_seed}");
    expect(row("picked", { ...danish, rows: [] })?.body?.name).toBe("✨ {library_name} Picked for You");
    expect(household?.title).toBe("👥 We've been watching");
  });

  it("builds Seasonal for each person when there is only one", () => {
    expect(row("seasonal")?.body?.build).toBe("shared");
    expect(row("seasonal", { answers: { who: "solo" } })?.body?.build).toBe("per_person");
  });

  it("keeps the AI row's own theme mode and takes setup's empty schedule", () => {
    const ai = row("ai-agent", { schedule: "" })?.body;
    expect(ai).toMatchObject({ theme_mode: "agent", schedule: "", theme_days: 7 });
  });
});

describe("rows the server has", () => {
  it("knows the Picked for You that replaced a deleted default row, and no other row like it", () => {
    const name = "✨ {library_name} Picked for You";
    expect(plan({ rows: [has({ name })] }).rows[0]?.existing?.id).toBe(9);
    expect(plan({ rows: [has({ name: "Short films", enabled: false })] }).rows[0]).toMatchObject({ existing: null, on: false });
    // While the default row is there, it is the one.
    expect(pickedRow([has({ name }), { ...DEFAULT_ROW, enabled: false }], name)?.id).toBe(DEFAULT_ROW.id);
  });

  it.each([
    ["because-you-watched", { max_seeds: 1 }],
    ["popular-here", { build: "shared" }],
    ["seasonal", { seasons: ["christmas"] }],
    ["more-tv", { unstarted_only: true, media: "show" }],
    ["from-your-watchlist", { watchlist_row: true }],
    ["seen-it-already", { rewatch: true }],
    ["ai-agent", { theme_mode: "agent", build: "shared", agent_tools: ["trending"] }],
  ] as const)("knows %s by what the row does", (id, patch) => {
    expect(existingRow(id, [DEFAULT_ROW, has(patch)], 10)?.id).toBe(9);
    expect(existingRow(id, [DEFAULT_ROW], 10)).toBeNull();
  });

  it("does not count an AI list, a themed row or a row with an end date as Popular", () => {
    for (const patch of [{ theme_mode: "agent" }, { theme_id: 3 }, { ends_at: "2027-01-01T00:00:00Z" }]) {
      expect(existingRow("popular-here", [has({ build: "shared", ...patch })], 10)).toBeNull();
    }
  });

  it("does not count an AI row about something else as What people are talking about", () => {
    const fromAnIdea = has({ theme_mode: "agent", build: "shared", agent_tools: ["similar", "popular"] });
    expect(existingRow("ai-agent", [fromAnIdea], 10)).toBeNull();
  });

  it("lists a switched-on row whatever is ticked, locked and not removable", () => {
    const made = plan({
      rows: [DEFAULT_ROW, has({ watchlist_row: true })],
      answers: { removed: ["from-your-watchlist", "picked"], ticks: { saved: false } },
    });
    expect(made.rows.find((one) => one.id === "from-your-watchlist")).toMatchObject({
      on: true,
      removed: false,
      body: null,
    });
    expect(made.rows[0]).toMatchObject({ id: "picked", on: true, removed: false });
    expect(made.ticks.find((tick) => tick.goal === "saved")).toMatchObject({ checked: true, locked: true });
  });

  it("suggests a switched-off row as usual and uses it instead of a new one", () => {
    const off = has({ watchlist_row: true, enabled: false });
    expect(ids({ rows: [DEFAULT_ROW, off] })).not.toContain("from-your-watchlist");
    const ticked = row("from-your-watchlist", { rows: [DEFAULT_ROW, off], answers: { ticks: { saved: true } } });
    expect(ticked).toMatchObject({ on: false, body: null });
    expect(ticked?.existing?.id).toBe(9);
  });
});

const prepared = (id: number, patch: object = {}): PreparedRow => ({
  row: { id: "picked", title: "Picked", why: "", existing: null, body: null, on: false, removed: false },
  collection: { id, slug: `row-${id}`, build: "per_person", seasons: [], ...patch } as unknown as Collection,
});

describe("the preview", () => {
  it("splits own and shared rows, leaving out AI lists and rows between seasons", () => {
    const rows = [
      prepared(1),
      prepared(2, { build: "shared" }),
      prepared(3, { build: "shared", theme_mode: "agent" }),
      prepared(4, { build: "shared", seasons: ["christmas"], season_status: { showing: null, next: null } }),
      prepared(5, { seasons: ["christmas"], season_status: { showing: {}, next: null } }),
    ];
    expect(previewIds(rows)).toEqual({ own: [1, 5], shared: [2] });
  });

  it("starts with whoever has watched the most among those who get rows", () => {
    const users = [
      wizardUser(1, "Alex", 3),
      { ...wizardUser(2, "Bo", 90), enabled: false } as User,
      wizardUser(3, "Cy", 40),
    ];
    const found = previewPeople(users);
    expect(found.people.map((user) => user.id)).toEqual([1, 3]);
    expect(found.first?.id).toBe(3);
  });

  it("starts with the owner while nobody's viewing has been counted, as in setup", () => {
    const owner = { ...wizardUser(2, "Robin", 0), user_type: "owner" } as User;
    expect(previewPeople([wizardUser(1, "Alex", 0), owner]).first?.id).toBe(2);
    expect(previewPeople([wizardUser(1, "Alex", 5), owner]).first?.id).toBe(1);
  });

  const person = wizardUser(3, "Cy", 40);
  const result = (over: object) => ({ slug: "cy", status: "ok", breakdown: [], ...over });
  const users = (over: object) => dryRun({ users: [result(over)] as never });

  it("shows the person's titles under the row's name on Plex", () => {
    const run = users({ breakdown: [titlesEntry("row-1", "✨ Movies Picked for You", "Heat")] });
    expect(rowResult(prepared(1), run, person)).toMatchObject({
      state: "titles",
      shelves: [{ name: "✨ Movies Picked for You" }],
    });
  });

  it("gives the run's own reason for an empty row", () => {
    expect(rowResult(prepared(1), users({ status: "skipped", reason: "Not enough yet." }), person)).toEqual({
      state: "note",
      note: "Not enough yet.",
    });
    expect(rowResult(prepared(1), users({ empty_reasons: { "row-1": "no_shows" } }), person)).toMatchObject({
      note: "Nothing yet: Cy hasn’t watched any shows, and this row is built from them.",
    });
  });

  it("reads a shared row from the run's shared rows", () => {
    const run = dryRun({
      shared_rows: [{ collection_slug: "row-2", status: "skipped", reason: "Nobody overlaps.", breakdown: [] }] as never,
    });
    expect(rowResult(prepared(2, { build: "shared" }), run, undefined)).toEqual({
      state: "note",
      note: "Nobody overlaps.",
    });
  });

  it("waits until the person is done or the run ends", () => {
    const running = dryRun({ finished_at: null, users: [result({ status: "pending" })] as never });
    expect(rowResult(prepared(1), running, person)).toEqual({ state: "waiting" });
    expect(rowResult(prepared(1), dryRun({ error: "Plex is down." }), person)).toEqual({
      state: "note",
      note: "Plex is down.",
    });
  });
});

describe("what a new row is given", () => {
  const poster = (id: string, over: Partial<PlanInput> = {}) => row(id, { rows: [], ...over })?.body?.poster;

  it("wears a text poster of its own name, with the person's name when each has their own", () => {
    expect(poster("picked")).toEqual({
      mode: "text",
      title: "✨ {library_name} Picked for You",
      subtitle: "{user}",
      style: "",
    });
    expect(poster("popular-here")).toMatchObject({ mode: "text", subtitle: "" });
  });

  it("keeps the poster title within the server's limit", () => {
    expect(poster("picked", { pickedName: "x".repeat(200) })?.title).toBe("x".repeat(120));
  });

  it("leaves the artwork to Plex when that is chosen", () => {
    const made = row("popular-here", { answers: { posters: "plex" } });
    expect(made?.body?.poster?.mode ?? "").toBe("");
    expect(made?.poster).toBeNull();
  });

  it("changes every night unless its template says otherwise", () => {
    const made = plan({ answers: { ticks: { old: true } } });
    const days = Object.fromEntries(made.rows.map((one) => [one.id, one.body?.refresh_days]));
    expect(days["popular-here"]).toBe(1);
    expect(days["seen-it-already"]).toBe(11);
  });

  it.each([
    ["named after a watch", { name: "Because you watched {top_seed}", refresh_days: 8 }, "new every night."],
    ["renamed, on its own cycle", { name: "Film night", refresh_days: 5 }, "some new every 5 days."],
  ])("gives the real cycle of a Because you watched row %s", (_case, over, ending) => {
    const own = { ...DEFAULT_ROW, id: 9, slug: "after", max_seeds: 1, size: 20, name_template: "", ...over };
    const made = plan({ rows: [own as Collection] }).rows.find((one) => one.id === "because-you-watched");
    expect(made?.gets).toBe(`20 titles, ${ending}`);
  });

  it("says how many titles it holds and how often they change", () => {
    const made = plan({ rows: [], answers: { ticks: { old: true } } });
    const gets = Object.fromEntries(made.rows.map((one) => [one.id, one.gets]));
    expect(gets).toMatchObject({
      picked: "15 titles, some new every night.",
      "because-you-watched": "20 titles, new every night.",
      "popular-here": "20 titles, some new every night.",
      seasonal: "",
      "seen-it-already": "15 titles, some new every 11 days.",
    });
  });
});

describe("setup and the Picked for You already there", () => {
  const picked = (over: object, input: Partial<PlanInput> = {}) =>
    plan({ rows: [{ ...DEFAULT_ROW, size: 15, ...over } as Collection], setup: true, ...input }).rows[0];

  it("shows what it is about to be given, at the size being set", () => {
    expect(picked({}, { rowSize: 25 })).toMatchObject({
      gets: "25 titles, some new every night.",
      poster: { person: true },
    });
  });

  it("shows a row the owner has set up as it is", () => {
    expect(picked({ refresh_days: 3 })).toMatchObject({ gets: "15 titles, some new every 3 days.", poster: null });
    expect(picked({ poster: { mode: "upload" } })).toMatchObject({ gets: "15 titles, some new every 8 days.", poster: null });
  });

  it("is not about to change it anywhere but setup", () => {
    expect(picked({}, { setup: false })).toMatchObject({ gets: "15 titles, some new every 8 days.", poster: null });
  });
});
