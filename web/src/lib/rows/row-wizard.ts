/**
 * "Choose your rows": the rows that follow from two answers and what the server can see, and how a dry
 * run's result reads for each. Pure; `use-row-wizard.ts` does the server work.
 */

import { emptyRowText } from "@/lib/people/empty-row";
import { byName, personName } from "@/lib/people/user-names";
import { userState } from "@/lib/people/user-state";
import { DEFAULT_ROW_SLUG, REFRESH_DAYS_DEFAULT, ROW_SIZE_DEFAULT } from "@/lib/constants";
import { plural } from "@/lib/format";
import { DECISION_TEXT, resolveRowName, type RowDecision } from "@/lib/runs/run-rows";
import { AGENT_DEFAULT_DAYS } from "@/lib/rows/agent";
import { blankInput, OVER_TIME_DEFAULTS, themedName, toInput } from "@/lib/rows/collections";
import { followsAWatch, rowKindOf } from "@/lib/rows/row-kinds";
import { findRowTemplate, inLanguage, watchedAtHomeName } from "@/lib/rows/row-templates";
import { isBetweenSeasons, seasonStatusLine } from "@/lib/seasons/seasons";
import type { Collection, CollectionBody, Pick, RunDetail, User, WizardFacts } from "@/lib/types";

export type Who = "home" | "friends" | "solo";

export const WHO_CHOICES: readonly { id: Who; label: string }[] = [
  { id: "home", label: "My household" },
  { id: "friends", label: "Friends and family in their own homes" },
  { id: "solo", label: "Just me" },
];

export type Goal = "like" | "all" | "shows" | "old" | "saved" | "season" | "talk";

export const GOALS: readonly { id: Goal; label: string }[] = [
  { id: "like", label: "More like what they just watched" },
  { id: "all", label: "What everyone here is watching" },
  { id: "shows", label: "A new show to start" },
  { id: "old", label: "Old favourites to watch again" },
  { id: "saved", label: "Things they saved to watch" },
  { id: "season", label: "Films for the season" },
  { id: "talk", label: "What people are talking about" },
];

/** Picked for You, or a row template's id. */
export type RowId =
  | "picked"
  | "because-you-watched"
  | "popular-here"
  | "seasonal"
  | "more-tv"
  | "from-your-watchlist"
  | "seen-it-already"
  | "ai-agent";

/** The rows beside Picked for You, in the order they are listed. */
const GOAL_ROWS: readonly { goal: Goal; id: Exclude<RowId, "picked">; name: string }[] = [
  { goal: "like", id: "because-you-watched", name: "Because you watched" },
  { goal: "all", id: "popular-here", name: "Popular on this server" },
  { goal: "season", id: "seasonal", name: "Seasonal" },
  { goal: "shows", id: "more-tv", name: "More TV to watch" },
  { goal: "saved", id: "from-your-watchlist", name: "From your watchlist" },
  { goal: "old", id: "seen-it-already", name: "Watch it again" },
  { goal: "talk", id: "ai-agent", name: "AI row" },
];

export interface WizardAnswers {
  who?: Who;
  /** Only what the owner changed: an untouched tick follows the facts. */
  ticks?: Partial<Record<Goal, boolean>>;
  removed?: RowId[];
  posters?: Posters;
}

/** Whose posters new rows get: Shortlist's text posters, or the artwork Plex makes itself. */
export type Posters = "shortlist" | "plex";

// The server's limit on a poster's title.
const POSTER_TITLE_MAX = 120;

/** The text poster a row is given: its own name, and whose it is when each person has their own. */
export function shortlistPoster(name: string, shared: boolean) {
  return {
    mode: "text" as const,
    title: [...name].slice(0, POSTER_TITLE_MAX).join(""),
    subtitle: shared ? "" : "{user}",
    style: "",
  };
}

/** What a row gets when nobody has chosen: titles that change every day and Shortlist's text poster. */
export const SETUP_DEFAULTS: { refreshDays: number; posters: Posters } = { refreshDays: 1, posters: "shortlist" };

export const NO_POSTER = { mode: "" as const, title: "", subtitle: "", style: "" };

/**
 * Whether setup gives a row that is already there its own poster and refresh cycle: one it gave them to before
 * (`given`), or Picked for You while nobody has chosen either.
 */
export function takesSetupDefaults(row: Collection, picked: boolean, given: readonly number[]): boolean {
  return given.includes(row.id) || (picked && !row.poster?.mode && row.refresh_days == null);
}

export function defaultWho(facts: WizardFacts): Who {
  if (facts.people <= 1) return "solo";
  return facts.home_people * 2 >= facts.people ? "home" : "friends";
}

/** Why a goal can't work here, or null. */
export function blockedReason(goal: Goal, who: Who, facts: WizardFacts): string | null {
  if (goal === "all") {
    if (who === "solo") return "It needs at least two people.";
    if (facts.watched_by_two !== null && facts.watched_by_two < 5) {
      return "Too few titles have been watched by more than one person.";
    }
  }
  if (goal === "saved" && facts.watchlists === 0) return "Shortlist found no titles on anyone’s Plex Watchlist.";
  if (goal === "talk" && !facts.ai) return "It needs an AI provider.";
  if (goal === "shows" && facts.shows === 0) return "You have no shows.";
  if ((goal === "like" || goal === "season") && facts.films === 0) return "You have no films.";
  return null;
}

function tickedByDefault(goal: Goal, who: Who): boolean {
  if (goal === "old") return who === "solo";
  return goal === "like" || goal === "season" || goal === "all" || goal === "talk";
}

/** Whether a row the server has does what a suggested row does, judged by its settings and not its name. */
const DOES: Record<Exclude<RowId, "picked">, (row: Collection, globalMaxSeeds: number) => boolean> = {
  "because-you-watched": (row, globalMaxSeeds) => kindOf(row, globalMaxSeeds) === "byw",
  "popular-here": (row, globalMaxSeeds) =>
    kindOf(row, globalMaxSeeds) === "popular" && !row.theme_id && row.theme_mode !== "agent",
  seasonal: (row) => (row.seasons?.length ?? 0) > 0,
  "more-tv": (row) => Boolean(row.unstarted_only) && row.media !== "movie" && !row.trailer_row,
  "from-your-watchlist": (row) => Boolean(row.watchlist_row),
  "seen-it-already": (row, globalMaxSeeds) => kindOf(row, globalMaxSeeds) === "again",
  // Only one that looks outside the server is about what people are talking about.
  "ai-agent": (row) =>
    row.theme_mode === "agent" && (row.agent_tools ?? []).some((tool) => tool === "trending" || tool === "web"),
};

/** The default row is never asked about by name, so the name Settings gives it isn't needed. */
function kindOf(row: Collection, globalMaxSeeds: number) {
  return rowKindOf(toInput(row), { isDefault: false, globalMaxSeeds, defaultRowName: "" }).kind;
}

/** The server's row for a suggestion, a switched-on one first. A row with an end date is nobody's. */
export function existingRow(id: Exclude<RowId, "picked">, rows: Collection[], globalMaxSeeds: number): Collection | null {
  const matches = rows.filter(
    (row) => !row.ends_at && row.slug !== DEFAULT_ROW_SLUG && DOES[id](row, globalMaxSeeds),
  );
  return matches.find((row) => row.enabled) ?? matches[0] ?? null;
}

/**
 * The server's Picked for You. The default row can be deleted, and the one made here in its place gets
 * another slug, so then it is the row with that name: any other row like it may be for a few people only.
 */
export function pickedRow(rows: Collection[], pickedName: string): Collection | null {
  return (
    rows.find((row) => row.slug === DEFAULT_ROW_SLUG) ??
    rows.find((row) => !row.ends_at && row.build === "per_person" && row.name === pickedName) ??
    null
  );
}

/** An ISO date (`2027-01-15`) as the server's calendar day, not a UTC instant. */
function localDay(iso: string): Date {
  const [year = 0, month = 1, day = 1] = iso.split("-").map(Number);
  return new Date(year, month - 1, day);
}

/** "15 January". */
export function dayAndMonth(iso: string): string {
  return localDay(iso).toLocaleDateString(undefined, { day: "numeric", month: "long" });
}

function seasonalReason(facts: WizardFacts, today: Date): string {
  const season = facts.next_season;
  if (!season) return "Hidden between seasons.";
  const when =
    localDay(season.starts) <= today
      ? `${season.name} is on now.`
      : `Next is ${season.name}, from ${dayAndMonth(season.starts)}.`;
  return `${when} Hidden between seasons.`;
}

function watchedByTwo(count: number): string {
  return `${plural(count, "title")} ${count === 1 ? "was" : "were"} watched by more than one person in the last 30 days.`;
}

function reasonFor(id: RowId, facts: WizardFacts, today: Date, existing: Collection | null): string {
  switch (id) {
    case "picked":
      return "From what each person watched.";
    case "because-you-watched":
      return "More like the last film they finished.";
    case "popular-here":
      return "What several people watched this month.";
    case "seasonal": {
      // A row they have can follow other seasons than the template's.
      const own = seasonStatusLine(existing?.season_status);
      return own ? `${own}.` : seasonalReason(facts, today);
    }
    case "from-your-watchlist": {
      const count = facts.watchlists;
      if (!count) return "Titles on each person’s Plex Watchlist that you already have.";
      return `${plural(count, "person", "people")} ${count === 1 ? "has" : "have"} a Plex Watchlist.`;
    }
    case "more-tv":
      return "Shows they have never started.";
    case "seen-it-already":
      return "Titles they finished a while ago.";
    case "ai-agent":
      return "Each week your AI looks up what is popular and picks from what you have. It uses your AI provider.";
  }
}

/** What the wizard changes in a template, for this server and this answer. */
function templatePatch(
  id: RowId,
  who: Who,
  facts: WizardFacts,
  pickedName: string,
  language: string,
): Partial<CollectionBody> {
  if (id === "picked") return { name: pickedName };
  if (id === "popular-here") {
    const fewShared = (facts.watched_by_three !== null && facts.watched_by_three < 5) || facts.people < 6;
    return {
      ...(fewShared ? { min_watchers: 2 } : {}),
      ...(who === "home" ? { name: watchedAtHomeName(language) } : {}),
    };
  }
  // A shared row needs two people watching.
  if (id === "seasonal" && who === "solo") return { build: "per_person" };
  if (id === "ai-agent") return { theme_days: AGENT_DEFAULT_DAYS };
  return {};
}

function rowBody(
  id: RowId,
  who: Who,
  facts: WizardFacts,
  pickedName: string,
  language: string,
  schedule: string | undefined,
  posters: Posters,
): CollectionBody {
  const template = findRowTemplate(id === "picked" ? "picked-for-you" : id);
  const body: CollectionBody = {
    ...blankInput(),
    ...OVER_TIME_DEFAULTS,
    ...(template && inLanguage(template, language).values),
    ...templatePatch(id, who, facts, pickedName, language),
    theme_id: null,
    hub_anchor: {},
    ...(schedule === undefined ? {} : { schedule }),
  };
  return {
    ...body,
    // Null would mean the server's default, which is days between changes.
    refresh_days: body.refresh_days ?? SETUP_DEFAULTS.refreshDays,
    ...(posters === "shortlist" ? { poster: shortlistPoster(body.name ?? "", body.build === "shared") } : {}),
  };
}

/** "15 titles, some new every night." A row that follows a watch is rebuilt nightly, whatever its own cycle. */
function getsLine(id: RowId, size: number, days: number, afterAWatch: boolean): string {
  // A seasonal row's line says when it shows, which is what decides what they see.
  if (id === "seasonal") return "";
  const titles = plural(size, "title");
  // An AI list has its own cycle, which its reason already says.
  if (id === "ai-agent") return `${titles}.`;
  if (afterAWatch) return `${titles}, new every night.`;
  if (days <= 0) return `${titles}, which never change.`;
  return days === 1 ? `${titles}, some new every night.` : `${titles}, some new every ${days} days.`;
}

export interface PlannedRow {
  id: RowId;
  /** The name as people will see it, with no library in it. */
  title: string;
  why: string;
  /** How many titles it holds and how often they change. */
  gets?: string;
  /** Set when the row wears a text poster. `person` says it carries each person's name. */
  poster?: { person: boolean } | null;
  /** The server's row that already does this, used instead of making another. */
  existing: Collection | null;
  /** What to create when there is no such row. */
  body: CollectionBody | null;
  /** Switched on already: listed whatever is ticked, and not removable here. */
  on: boolean;
  removed: boolean;
}

export interface RowPlan {
  who: Who;
  ticks: { goal: Goal; label: string; checked: boolean; locked: boolean }[];
  rows: PlannedRow[];
  notSuggested: { goal: Goal; title: string; why: string }[];
}

export interface PlanInput {
  facts: WizardFacts;
  answers: WizardAnswers;
  /** The server's rows, without any this visit made. */
  rows: Collection[];
  globalMaxSeeds: number;
  /** Picked for You's name template. */
  pickedName: string;
  /** What new rows are named in (`row.language`). */
  language: string;
  /** Setup sends `""`: nothing runs before it is finished. */
  schedule?: string;
  /** Setup gives Picked for You, which is already there, the same defaults as a new row. */
  setup?: boolean;
  /** The rows setup gave its defaults on an earlier visit to this step, which still follow the answers. */
  given?: readonly number[];
  /** `row.size`: the default row's size. */
  rowSize?: number;
  /** `recommendations.refresh_days`: what a row with no cycle of its own follows. */
  refreshDays?: number;
  today?: Date;
}

export function planRows(input: PlanInput): RowPlan {
  const { facts, answers, rows, globalMaxSeeds, pickedName, language, schedule, today = new Date() } = input;
  const { setup = false, given = [], rowSize, refreshDays = REFRESH_DAYS_DEFAULT } = input;
  const posters = answers.posters ?? SETUP_DEFAULTS.posters;
  const who = answers.who ?? defaultWho(facts);
  const removed = new Set(answers.removed ?? []);
  const plan: RowPlan = { who, ticks: [], rows: [], notSuggested: [] };

  const add = (id: RowId, existing: Collection | null) => {
    const body = existing ? null : rowBody(id, who, facts, pickedName, language, schedule, posters);
    const adopted = setup && existing !== null && takesSetupDefaults(existing, id === "picked", given);
    const size = (existing?.slug === DEFAULT_ROW_SLUG ? rowSize : undefined) ?? existing?.size ?? body?.size ?? ROW_SIZE_DEFAULT;
    const input = existing ? toInput(existing) : body;
    // Only its own name or its turns are read here: the default row is never a "Because you watched" one.
    const afterAWatch =
      id === "because-you-watched" && input !== null && followsAWatch(input, { isDefault: false, defaultRowName: "" });
    const days = (existing ?? body)?.refresh_days ?? (adopted ? SETUP_DEFAULTS.refreshDays : refreshDays);
    const chosen = posters === "shortlist" ? "text" : undefined;
    const worn = adopted ? chosen : (existing ?? body)?.poster?.mode;
    const template =
      id === "picked" ? pickedName : existing ? themedName(existing, existing.name) : (body?.name ?? "");
    plan.rows.push({
      id,
      title: resolveRowName(template, { user: "their name" }),
      why: reasonFor(id, facts, today, existing),
      gets: getsLine(id, size, days, afterAWatch),
      poster: worn === "text" ? { person: (existing ?? body)?.build !== "shared" } : null,
      existing,
      body,
      on: Boolean(existing?.enabled),
      removed: !existing?.enabled && removed.has(id),
    });
  };

  add("picked", pickedRow(rows, pickedName));
  for (const { goal, id, name } of GOAL_ROWS) {
    const existing = existingRow(id, rows, globalMaxSeeds);
    const on = Boolean(existing?.enabled);
    const why = blockedReason(goal, who, facts);
    if (why && !on) {
      plan.notSuggested.push({ goal, title: name, why });
      continue;
    }
    const checked = on || (answers.ticks?.[goal] ?? tickedByDefault(goal, who));
    plan.ticks.push({ goal, label: GOALS.find((one) => one.id === goal)?.label ?? name, checked, locked: on });
    if (checked) add(id, existing);
  }
  plan.ticks.sort((a, b) => GOALS.findIndex((g) => g.id === a.goal) - GOALS.findIndex((g) => g.id === b.goal));
  return plan;
}

/** "We found …", leaving out whatever couldn't be told. */
export function foundLine(facts: WizardFacts): string {
  const things = [
    plural(facts.people, "person", "people"),
    facts.films === null ? "" : plural(facts.films, "film"),
    facts.shows === null ? "" : plural(facts.shows, "show"),
  ].filter(Boolean);
  const last = things.pop() ?? "";
  const sentences = [`We found ${things.length > 0 ? `${things.join(", ")} and ${last}` : last}.`];
  const { watched_by_two: shared, watchlists } = facts;
  if (shared && facts.people > 1) {
    sentences.push(watchedByTwo(shared));
  }
  if (watchlists) {
    sentences.push(`${plural(watchlists, "person", "people")} ${watchlists === 1 ? "has" : "have"} a Plex Watchlist.`);
  }
  if (facts.ai) sentences.push("You have an AI provider.");
  return sentences.join(" ");
}

/** A row on the server, ready to preview and switch on. */
export interface PreparedRow {
  row: PlannedRow;
  collection: Collection;
}

export const isAiList = ({ collection }: PreparedRow) => collection.theme_mode === "agent";

/** The row ids for the two dry runs. A run named for a person never builds a shared row. */
export function previewIds(prepared: PreparedRow[]): { own: number[]; shared: number[] } {
  const built = prepared.filter((one) => !isAiList(one) && !isBetweenSeasons(one.collection));
  const ids = (shared: boolean) =>
    built.filter((one) => (one.collection.build === "shared") === shared).map((one) => one.collection.id);
  return { own: ids(false), shared: ids(true) };
}

/**
 * The people a row can be previewed for, and the one to start with: whoever has watched the most, or the
 * owner while nobody's viewing has been counted yet, as in setup.
 */
export function previewPeople(users: User[]): { people: User[]; first: User | undefined } {
  const people = users
    .filter((user) => !user.departed && userState(user) === "on")
    .sort(byName);
  const start = people.find((user) => user.user_type === "owner") ?? people[0];
  const first = people.reduce(
    (best, user) => ((user.history_depth ?? 0) > (best?.history_depth ?? 0) ? user : best),
    start,
  );
  return { people, first };
}

export interface Shelf {
  key: string;
  /** The row's name on Plex, for one library. */
  name: string;
  picks: Pick[];
}

export type RowResult =
  | { state: "waiting" }
  | { state: "titles"; shelves: Shelf[] }
  | { state: "note"; note: string };

function shelvesOf(breakdown: RunDetail["users"][number]["breakdown"], slug: string): Shelf[] {
  return breakdown
    .filter((entry) => entry.row_slug === slug && entry.picks.length > 0)
    .map((entry) => ({
      key: entry.library_key,
      name: entry.row_title,
      picks: [...entry.picks].sort((a, b) => a.rank - b.rank),
    }));
}

const NOTHING = "No titles for this row this time.";

/** What a dry run holds for one row: the person's own result, or the shared row's. */
export function rowResult(prepared: PreparedRow, run: RunDetail | undefined, person: User | undefined): RowResult {
  if (!run) return { state: "waiting" };
  const { slug, build } = prepared.collection;
  const finished = run.finished_at !== null;
  const unfinished: RowResult = finished ? { state: "note", note: run.error ?? NOTHING } : { state: "waiting" };

  if (build === "shared") {
    const result = run.shared_rows.find((one) => one.collection_slug === slug);
    if (!result || result.status === "pending") return unfinished;
    const shelves = shelvesOf(result.breakdown, slug);
    if (shelves.length > 0) return { state: "titles", shelves };
    return { state: "note", note: result.reason ?? result.error ?? NOTHING };
  }

  const result = run.users.find((one) => one.slug === person?.slug);
  if (!result || result.status === "pending") return unfinished;
  const shelves = shelvesOf(result.breakdown, slug);
  if (shelves.length > 0) return { state: "titles", shelves };
  const decision = result.rows_considered?.[slug];
  if (decision && decision !== "due" && decision in DECISION_TEXT) {
    return { state: "note", note: DECISION_TEXT[decision as RowDecision].forPerson(prepared.row.title) };
  }
  const empty = result.empty_reasons?.[slug];
  if (empty && empty !== "unknown" && person) {
    return { state: "note", note: emptyRowText(empty, personName(person)) };
  }
  return { state: "note", note: result.reason ?? result.error ?? NOTHING };
}
