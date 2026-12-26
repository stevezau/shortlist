import type { RunDetail, RunLogEntry } from "@/lib/types";
import { joinList, plural } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import {
  isServerStage,
  isTailStage,
  progressLabel,
  STAGE_LABELS,
} from "@/lib/runs/run-stages";

/** How often a run that has not finished is re-fetched when the live stream tells us nothing. */
const RUN_POLL_FALLBACK_MS = 5_000;

/** A run as the poll predicates read it — only whether it has settled matters. */
type Settleable = { finished_at: string | null };

/**
 * How often to re-fetch ONE run, or `false` once it has settled.
 *
 * Exists because the only other thing that refreshes an in-flight run is the live SSE stream
 * (`run-detail.tsx` and `runs.tsx` both wire `run.finished` to `invalidateQueries`) — and
 * `EventSource` replays nothing it missed while it was disconnected. Its `onerror` retries with
 * backoff up to 30s forever, and until it reconnects `run.finished` is never delivered, so a run
 * that has ended still reads "Running" with a ticking timer. That is how a dropped connection (rather than an idle one) leaves a finished run on "Running",
 * and it is also what leaves a cancelled run stuck on "Stopping…": cancelling records `cancel_requested`, and only the
 * stream ever reports that the run then actually stopped.
 *
 * `false` once `finished_at` is set, so a settled run is never re-fetched for nothing.
 */
export function runRefetchIntervalMs(
  run: Settleable | undefined,
): number | false {
  return run && !run.finished_at ? RUN_POLL_FALLBACK_MS : false;
}

/**
 * {@link runRefetchIntervalMs} for the paged runs list: poll while ANY page holds an unfinished run.
 *
 * Every page, not just the first: the list is fetched in chunks and "Load more" keeps the older,
 * already-settled pages in the cache beside the live one.
 */
export function runsListRefetchIntervalMs(
  pages: Settleable[][] | undefined,
): number | false {
  if (!pages) return false;
  return pages.some((page) => page.some((run) => !run.finished_at))
    ? RUN_POLL_FALLBACK_MS
    : false;
}

/** The engine's candidate sources, as the owner knows them (`candidates.gather_candidates` keys). */
const SOURCE_NAMES: Record<string, string> = {
  tmdb_similar: "TMDB",
  tmdb_discover: "TMDB",
  trakt: "Trakt",
  llm_web: "AI web search",
};

/** The status in the shapes our clients and libraries write it: "HTTP 503", "(500)", "'502 Bad Gateway'".
 *  A bare number is not enough: a TMDB path carries title ids that look like statuses. */
const statusIn = (raw: string, codes: string) => raw.match(new RegExp(`(?:HTTP |\\(|')(${codes})\\b`))?.[1];

/** The sentence for a recognised engine error, or `null` for anything unrecognised. The single source of
 *  truth for both `friendlyError` (what to SAY) and `errorBucket` (what counts as "the same problem").
 *  An error rarely says which server failed, so only the sources' own failure names one. */
function knownError(raw: string): string | null {
  // First: the reasons inside it carry statuses and timeouts of their own.
  if (/every candidate source failed/.test(raw)) {
    const names = [...raw.matchAll(/\b(\w+): /g)].flatMap(([, key = ""]) => SOURCE_NAMES[key] ?? []);
    const who = names.length > 0 ? joinList([...new Set(names)].sort()) : "any of its sources";
    return `Couldn’t get suggestions from ${who}, so the row was left as it was. This usually clears on the next run.`;
  }
  const status = statusIn(raw, "50\\d") ?? (/internal_server_error/i.test(raw) ? "500" : undefined);
  if (status) {
    return `A server Shortlist depends on returned a ${status} error while this row was being built. The full error says which one. This usually clears on the next run.`;
  }
  if (/timed?\s?out|timeout/i.test(raw)) {
    return "A request to a server Shortlist depends on timed out while this row was being built. The full error says which one. This usually clears on the next run.";
  }
  if (statusIn(raw, "429") || /too many requests/i.test(raw)) {
    return "A server Shortlist depends on rate-limited a request (429). The full error says which one. This usually clears on the next run.";
  }
  return null;
}

/** Whose row failed: one person's, or a shared row built once for the server. */
export type FailedRowKind = "person" | "shared";

/** A one-line, plain-English take on a raw engine/Plex error — the raw text stays available below. */
export function friendlyError(raw: string, kind: FailedRowKind = "person"): string {
  const row = kind === "shared" ? "this shared row" : "this person’s row";
  return knownError(raw) ?? `Couldn’t build ${row}. See the log for the error.`;
}

/**
 * A bucket key for "N people failed with the same problem" — deliberately NARROWER than
 * `friendlyError`. `friendlyError` returns one generic sentence for any unrecognised error, so
 * bucketing on ITS return value grouped five unrelated failures under a claim that they were the
 * same problem. Only recognised errors that read the same are claimed to match; an unrecognised error
 * gets no bucket (`null`) and is never counted toward the banner.
 */
export function errorBucket(raw: string): string | null {
  return knownError(raw);
}

/** The people whose rows failed for one reason: its raw text, and the plain sentence if it is a known one. */
export type FailureGroup = { raw: string; known: string | null; people: string[] };

/**
 * A run's per-person failures, grouped by cause, most people first.
 *
 * Grouped on `errorBucket`, NOT on the raw string: the engine stores `f"{type(e).__name__}: {e}"` and a
 * plexapi message embeds the person's own ratingKey and row title, so one PMS outage never produces two
 * equal strings. An unrecognised error groups only with its exact text.
 */
export function failuresByReason(users: RunDetail["users"]): FailureGroup[] {
  const groups = new Map<string, FailureGroup>();
  for (const user of users) {
    if (!user.error) continue;
    const known = errorBucket(user.error);
    const key = known ?? `raw:${user.error}`;
    const group = groups.get(key) ?? { raw: user.error, known, people: [] };
    group.people.push(personName(user));
    groups.set(key, group);
  }
  return [...groups.values()].sort((a, b) => b.people.length - a.people.length);
}

/** Whether the run page's failure banner names the people who failed. Otherwise it is absent, or showing a
 *  run-level error or refused share filters, and the Rows tab is where a shared cause gets said. */
export function bannerListsPeople(run: RunDetail): boolean {
  return (
    run.status === "error" &&
    !run.error &&
    (run.promotion_blockers ?? []).length === 0 &&
    run.users.some((user) => user.error)
  );
}

/** Rank colour by tier — neutral, because amber marks the one primary action on a screen. The first
 *  ten read at full strength and lower ones recede. */
export function rankClass(rank: number): string {
  if (rank <= 10) return "text-foreground";
  return "text-muted-foreground";
}

/** Plain-English names for the AI steps in an llm_tokens_by_step map. */
const STEP_LABELS: Record<string, string> = {
  curate: "final picks",
  llm_web: "web search",
  llm_library: "library scan",
};

/** ["final picks 12,340", "web search 4,100"] for a by-step token map, largest first, zeros dropped.
 *  Empty when fewer than two steps used tokens: one step IS the total, and web search has been the
 *  only AI step since final picks moved into code (2026-07-23), so every newer run would repeat it. */
export function tokenSteps(byStep?: Record<string, number>): string[] {
  if (!byStep) return [];
  const used = Object.entries(byStep).filter(([, n]) => n > 0);
  if (used.length < 2) return [];
  return used
    .sort((a, b) => b[1] - a[1])
    .map(([step, n]) => `${STEP_LABELS[step] ?? step} ${n.toLocaleString()}`);
}

/** "final picks 12,340 · web search 4,100" for a by-step token map, or "" when empty. Callers wrap
 *  it in parentheses or not, whichever their sentence needs — the two previous copies differed only
 *  by that punctuation. */
export function tokenStepBreakdown(byStep?: Record<string, number>): string {
  return tokenSteps(byStep).join(" · ");
}

/** " · N web search(es)" when any ran, else "". Shown apart from tokens because an external search is
 * billed (or rate-limited) per REQUEST, not per token. Deliberately names no vendor: the same counter
 * serves Exa and a self-hosted SearXNG. */
export function webSearchSummary(count?: number): string {
  if (!count) return "";
  return ` · ${plural(count, "web search", "web searches")}`;
}

/**
 * The breakdown behind a row's total time, as one sentence for a `title`.
 *
 * Not "25ms · 8ms waiting · shared setup 159ms", which is three numbers and two
 * engineer concepts: "waiting" is blocked on the Plex write lock, and "shared setup" is work
 * amortised across everyone in the run. Neither is something the owner acts on, and neither is
 * guessable. The total is what belongs on screen; this is what belongs behind it.
 *
 * @param durationMs This row's wall time, waiting included.
 * @param blockedMs Of that, time spent waiting for the Plex write lock.
 * @param setupMs Shared setup this row drew on, or 0/undefined when there was none. NOT part of
 *   `durationMs` — it is one cost spread over every person in the run, so adding them would count
 *   the same milliseconds once per person.
 * @param format How to render a duration, so this stays consistent with the number on screen.
 * @returns The sentence, or "" when there is nothing worth explaining.
 */
export function rowTimingTitle(
  durationMs: number,
  blockedMs: number,
  setupMs: number | undefined,
  format: (ms: number) => string,
): string {
  const parts: string[] = [];
  if (blockedMs > 0) {
    parts.push(
      `${format(durationMs - blockedMs)} working, ${format(blockedMs)} waiting for the Plex write lock`,
    );
  }
  if (setupMs && setupMs > 0) {
    parts.push(
      `a further ${format(setupMs)} of setup was shared across everyone in this run`,
    );
  }
  if (parts.length === 0) return "";
  return `${format(durationMs)} for this row: ${parts.join("; ")}.`;
}

/** What the run is doing right now, and whether that is the server-wide tail. */
type RunPhase = {
  /** The phrase itself — "merging share filters 12/46". */
  label: string;
  /** True once every person is terminal and only server-wide work is left, which is the only time
   *  the header may say "Finishing up". */
  tail: boolean;
};

function phrase(entry: RunLogEntry): string {
  const label = STAGE_LABELS[entry.stage] ?? entry.stage;
  const progress = progressLabel(entry.counts ?? {});
  return progress ? `${label} ${progress}` : label;
}

/** The per-person roster the run declared, read defensively — `stats` is an open blob and a run
 *  recorded before `expected_users` existed simply has none. Never includes a shared row: those file
 *  under a synthetic `shared_<row>` slug and the API keeps them in `shared_rows`, not `users`.
 *
 *  Empty means "cannot count", NOT "count what we have". Falling back to `run.users` looks safer than
 *  it is: the pending entries in there are synthesised FROM this same roster, so without it every
 *  person present reads as finished and a run mid-flight would report "12 of 12 people done". */
function rosterOf(run: RunDetail): Set<string> {
  const stats = (run.stats ?? {}) as { expected_users?: unknown[] };
  const roster = new Set<string>();
  for (const entry of stats.expected_users ?? []) {
    const slug = (entry as { slug?: string })?.slug;
    if (slug) roster.add(slug);
  }
  return roster;
}

/** How many shared rows this run means to build, off its own manifest. */
function sharedRowCount(run: RunDetail): number {
  const stats = (run.stats ?? {}) as { expected_rows?: { build?: string }[] };
  return (stats.expected_rows ?? []).filter((row) => row?.build === "shared")
    .length;
}

/** How far the per-user stretch has got, or null before the first person starts.
 *
 *  Counted off the run's own roster and its per-person results — the same two fields the Rows tab
 *  counts, so the header can never disagree with the "9 of 46 people done" sitting beside it.
 *
 *  NOT tallied from the log, which was the first attempt at this: "a subject that isn't Shortlist"
 *  is not the same thing as "a person". The library index emits under the SECTION TITLE
 *  (`_library_index` in pipeline.py — "Movies", "TV Shows") and a shared row under
 *  `shared_<row>` (`run_shared` and `_shared_row` in rows/shared.py), so counting log subjects inflated the total by both — and because indexing
 *  runs inside `preparing`, it also declared the per-user stretch had begun before a single person
 *  had, replacing the one line that WAS accurate during setup.
 *
 *  The roster is therefore also the filter on the log: a section title and a `shared_*` slug are in
 *  nobody's roster, so neither can make an unstarted run look started.
 */
export function peopleProgress(
  run: RunDetail,
  entries: RunLogEntry[],
): { done: number; total: number } | null {
  const roster = rosterOf(run);
  if (roster.size === 0) return null;
  if (!entries.some((e) => e.stage !== "queued" && roster.has(e.user)))
    return null;
  const done = run.users.filter(
    (user) => roster.has(user.slug) && user.status !== "pending",
  ).length;
  return { done, total: roster.size };
}

/** One person the run is working on right now, and their newest log line. */
type InFlightPerson = { slug: string; name: string; entry: RunLogEntry };

/** Each person's newest log line once the run has started on them, keyed by slug. `queued` is
 *  written for everyone at the start, so it is not a start. The one rule for "has the run reached
 *  them", shared by the live card, the row cards and the person panel so they never disagree. */
export function startedLatest(entries: RunLogEntry[], slugs: Set<string>): Map<string, RunLogEntry> {
  const latest = new Map<string, RunLogEntry>();
  for (const entry of entries) {
    if (slugs.has(entry.user) && entry.stage !== "queued") latest.set(entry.user, entry);
  }
  return latest;
}

/** Everyone started but not finished, each with their newest line, sorted by name.
 *
 *  "43 of 46 people done" says how far the run has got, not what it is doing, and a run's last three
 *  people are exactly when the owner is watching and wondering why it is slow. Roster-filtered like
 *  `peopleProgress`, so a library index or a shared row is never mistaken for a person. */
export function inFlight(run: RunDetail, entries: RunLogEntry[]): InFlightPerson[] {
  const latest = startedLatest(entries, rosterOf(run));
  return run.users
    .filter((user) => user.status === "pending" && latest.has(user.slug))
    .map((user) => ({
      slug: user.slug,
      name: personName(user) || user.slug,
      entry: latest.get(user.slug)!,
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** The stage the run is in RIGHT NOW, phrased for the header.
 *
 *  Everything after the last person finishes is server-wide and would otherwise be silent — a run in its
 *  tail would look identical to a wedged one. Naming the phase is the whole point.
 *
 *  But "server-wide" is not the same as "the tail". Reading back to the newest `Shortlist` line and
 *  calling it the current phase meant that for the whole per-user stretch — the long part — the
 *  header reported `preparing`, emitted once before the index build and stale from the first person
 *  onward. Run #10 sat on "Finishing up · getting ready — reading your libraries" while the Rows tab
 *  next to it correctly read "9 of 46 people done". Per-user work gets counted here instead, and
 *  only a genuine `TAIL_STAGES` entry is allowed to claim the run is finishing.
 */
export function currentPhase(
  run: RunDetail,
  entries: RunLogEntry[],
): RunPhase | null {
  let server: RunLogEntry | null = null;
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i];
    if (entry && isServerStage(entry.user)) {
      server = entry;
      break;
    }
  }

  if (server?.stage === "finished") return null;
  if (server && isTailStage(server.stage))
    return { label: phrase(server), tail: true };

  const people = peopleProgress(run, entries);
  if (people) {
    // Everyone is terminal but `users_done` has not landed yet: `_deliver_phase` is still building
    // the shared rows, which belong to no person and so never move the count. Left on the people
    // line the header goes static for exactly the kind of multi-minute window it exists to
    // explain — one shared-row write into a TV library is ~16.5s on its own before curation.
    const shared = sharedRowCount(run);
    if (people.done >= people.total && shared > 0)
      return {
        label:
          shared === 1 ? "building the shared row" : "building shared rows",
        tail: false,
      };
    return {
      // Deliberately the Rows tab's own wording — the two sit on the same screen and disagreeing
      // about the same number in different words is what made the header look broken.
      label: `building rows: ${people.done} of ${plural(people.total, "person", "people")} done`,
      tail: false,
    };
  }

  return server ? { label: phrase(server), tail: false } : null;
}
