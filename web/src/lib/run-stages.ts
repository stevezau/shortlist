import { plural } from "@/lib/format";
import type { RunLogEntry } from "@/lib/types";

/** Pipeline stages in build order + human labels — shared by the first-run
 * wizard step, the global activity pill, and anything else narrating a run. */

export const RUN_STAGES = [
  "history",
  "candidates",
  "curating",
  "delivering",
] as const;

/** A person's stage once nothing more will happen to them in this run. */
export function isTerminalStage(stage: string | undefined): boolean {
  return stage === "done" || stage === "cold_start" || stage === "error" || stage === "skipped";
}

export const STAGE_LABELS: Record<string, string> = {
  queued: "queued",
  preparing: "getting ready: reading your libraries",
  indexing: "reading library…",
  indexed: "library read",
  "indexed (cached)": "library read",
  history: "reading watch history",
  candidates: "gathering candidates",
  curating: "choosing titles",
  delivering: "writing the row to Plex",
  // The tail phases, which run once for the whole server rather than per person. Without these
  // the activity pill froze on the last user's last stage for the duration — minutes of a
  // healthy run looking wedged.
  reading_history: "reading watch history",
  users_done: "all people done",
  filters: "merging share filters",
  promoting: "putting rows on Home",
  converging: "checking for stranded rows",
  converged: "stranded rows corrected",
  ordering: "ordering rows",
  shelves: "positioning rows on shelves",
  requesting: "asking Sonarr/Radarr for missing titles",
  finished: "run finished",
  done: "done",
  skipped: "skipped",
  error: "failed",
};

/** The server-wide phases, in the order `run()` performs them. Drives the "finishing up" header
 *  line and the Log tab's phase timeline. `queued`/per-user stages are deliberately absent —
 *  these are the phases that happen once, for everyone, after the last person is done. */
export const TAIL_STAGES = [
  "users_done",
  "filters",
  "promoting",
  "converging",
  "ordering",
  "shelves",
  "requesting",
  "finished",
] as const;

/** Is this a server-wide phase rather than one person's? The engine names the subject "Shortlist"
 *  for these; the log renders them without a person's name attached. */
export function isServerStage(userSlug: string): boolean {
  return userSlug === "Shortlist";
}

/** Is the run past its last person and into the server-wide tail? Only then is "Finishing up" true.
 *
 *  `preparing` is server-wide too but runs BEFORE anyone — treating "server-wide" as "the tail" is
 *  what let the header claim a run was finishing up while it was 9 people into 46. */
export function isTailStage(stage: string): boolean {
  // `converged` reports what `converging` did. It is not in TAIL_STAGES because the phase timeline draws
  // a bar for each of those, and this one would be an empty 0s.
  return stage === "converged" || (TAIL_STAGES as readonly string[]).includes(stage);
}

/** Stages that write to Plex or plex.tv. The one filter worth having on a privacy-sensitive app:
 *  "what did this run actually change on the server?" is a different question from "what did it do". */
const PLEX_WRITE_STAGES = new Set([
  "delivering",
  "filters",
  "promoting",
  "converging",
  "converged",
  "ordering",
  "shelves",
]);

export type LogFilter = "all" | "errors" | "writes" | "people";

export const LOG_FILTERS: { value: LogFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "errors", label: "Errors" },
  { value: "writes", label: "Plex writes" },
  { value: "people", label: "Per-person" },
];

export function matchesLogFilter(
  filter: LogFilter,
  stage: string,
  userSlug: string,
  /** The slugs of the run's people: a library title and a shared row are subjects too. */
  people: ReadonlySet<string>,
): boolean {
  switch (filter) {
    case "errors":
      return stage === "error";
    case "writes":
      return PLEX_WRITE_STAGES.has(stage);
    case "people":
      return people.has(userSlug);
    default:
      return true;
  }
}

/** The count keys that read as a number and a noun. */
const COUNTED_NOUNS: Record<string, string> = {
  history: "watched title",
  candidates: "candidate",
  picks: "pick",
  items: "item",
  wanted: "missing title",
  collections: "row",
};

/**
 * Plain-English phrasing for the per-stage count keys the engine emits, so the activity log reads in
 * human terms rather than raw jargon (a "seed" is a watched title the engine searches from, and is
 * never shown as "28 seeds").
 */
export function countLabel(key: string, value: number | string): string {
  if (key === "row") return rowName(value);
  if (key === "library") return String(value);
  const noun = COUNTED_NOUNS[key];
  if (noun) return plural(Number(value), noun);
  switch (key) {
    case "position":
      return `#${value} in line`;
    case "seeds":
      return `${value} used to find similar titles`;
    case "done":
      return String(value); // paired with `total` below into "3/5"
    case "total":
      return `of ${value}`;
    case "seconds":
      return `${value}s`;
    case "demoted":
      return `${value} taken down`;
    case "removed":
      return `${value} removed`;
    // A row's pending write, announced before it starts — an in-place update on a big library
    // runs for minutes, so the log says what is changing while it happens.
    case "creating":
      return `new row, ${titles(value)}`;
    case "adding":
      return `adding ${titles(value)}`;
    case "removing":
      return `removing ${titles(value)}`;
    default:
      return `${value} ${key}`;
  }
}

const UPDATE_KEYS = new Set(["adding", "removing"]);

function titles(count: number | string): string {
  return plural(Number(count), "title");
}

/** One log event's counts as a readable phrase: "3/5" for a counted phase, otherwise each count in
 *  plain English joined with " · ". */
export function describeCounts(
  counts: Record<string, number | string>,
): string {
  return progressLabel(counts) ?? countLabels(counts).join(" · ");
}

/** Each count in plain English, in order. An update that only removes does not also claim to be
 *  "adding 0 titles". */
function countLabels(counts: Record<string, number | string>, skip: string[] = []): string[] {
  return Object.entries(counts)
    .filter(([key, value]) => !skip.includes(key) && !(UPDATE_KEYS.has(key) && value === 0))
    .map(([key, value]) => countLabel(key, value));
}

/** "3/5" for the phases that count out per-account work, so a long phase reads as moving rather
 *  than as a single line that sits there for minutes. Null when this isn't a counted phase. */
export function progressLabel(counts: Record<string, unknown>): string | null {
  const done = counts.done;
  const total = counts.total;
  if (typeof done !== "number" || typeof total !== "number") return null;
  return `${done}/${total}`;
}

/** A row name as the engine sent it. The pre-write `delivering` and `curating` lines carry the row's
 *  TEMPLATE, not its rendered title, so "{top_seed}" is elided rather than shown as code. */
function rowName(value: unknown): string {
  return typeof value === "string" ? value.replace(/\{\w+\}/g, "…") : "";
}

/**
 * A person's latest log line as one status sentence — what the run is doing for them right now.
 *
 * `delivering` arrives twice per row. First with just the row, BEFORE the write lock: every person's
 * Plex writes queue on that lock, and the row's current membership is read under it, so that line
 * means "waiting for Plex". Calling it "writing the row to Plex" is what left one name beside those
 * words in the sidebar for minutes. Then, once the change is known, with the `library` and what it
 * is adding/removing/creating — that one really is the write, and it is spelled out.
 */
export function describeStage(
  stage: string,
  counts: Record<string, number | string> = {},
): string {
  const label = STAGE_LABELS[stage] ?? stage;
  const delivery = deliveryPhase(stage, counts);
  if (delivery === "writing") return `${label}: ${describeCounts(counts)}`;
  const row = rowName(counts.row);
  const lead = delivery === "waiting" ? WAITING_FOR_PLEX : label;
  return row ? `${lead}: ${row}` : lead;
}

/** The first `delivering` line, said one way everywhere it shows. */
const WAITING_FOR_PLEX = "waiting for Plex";

/** Which of the two `delivering` lines this is (see describeStage): waiting on the write lock, or
 *  the write itself, which names its library. Null for every other stage. */
export function deliveryPhase(
  stage: string,
  counts: Record<string, number | string> = {},
): "writing" | "waiting" | null {
  if (stage !== "delivering") return null;
  return typeof counts.library === "string" && counts.library ? "writing" : "waiting";
}

/** What a write changes, as a clause: "adding 10 titles, removing 3 titles". */
export function writeChange(counts: Record<string, number | string>): string {
  return countLabels(counts, ["row", "library"]).join(", ");
}

/** A lowercase log label as the start of a status line: "reading library…" → "Reading library". */
export function sentenceCase(text: string): string {
  const trimmed = text.replace(/…$/, "");
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
}

type StageCounts = Record<string, number | string>;

export type PersonPhase = "writing" | "waiting" | "working";

/** Where one person's build is right now, in the few words that fit beside their name. */
export function personStatus(
  stage: string,
  counts: StageCounts = {},
): { text: string; phase: PersonPhase } {
  const delivery = deliveryPhase(stage, counts);
  if (delivery === "writing") return { text: `Writing to ${String(counts.library)}`, phase: "writing" };
  if (delivery === "waiting") return { text: sentenceCase(WAITING_FOR_PLEX), phase: "waiting" };
  return { text: sentenceCase(STAGE_LABELS[stage] ?? stage), phase: "working" };
}

type PersonStepState = "done" | "active" | "todo";

interface PersonStep {
  stage: string;
  label: string;
  state: PersonStepState;
  /** When the step last reported; absent for a step not reached yet. */
  ts?: string;
  /** What the active step is working on: the row, and for a write what it changes. */
  detail?: string;
}

/** Each per-person stage named as a step. The order is RUN_STAGES', so a new stage lands here too. */
const STEP_LABELS: Record<(typeof RUN_STAGES)[number], string> = {
  history: "Read watch history",
  candidates: "Find candidates",
  curating: "Choose titles",
  delivering: "Write the row to Plex",
};
const PERSON_STEPS = RUN_STAGES.map((stage) => ({ stage, label: STEP_LABELS[stage] }));

/** The step list has no row column, so the active step names the row, and for a write its library. */
function activeDetail(stage: string, counts: StageCounts): string | undefined {
  const row = rowName(counts.row);
  const delivery = deliveryPhase(stage, counts);
  if (delivery === "writing") {
    const change = writeChange(counts);
    const where = row ? `${row} in ${String(counts.library)}` : String(counts.library);
    return change ? `${where}: ${change}` : where;
  }
  if (delivery === "waiting") return sentenceCase(describeStage(stage, counts));
  return row || undefined;
}

/**
 * One person's build as a step list, from their own log lines. A person with several rows goes
 * round the later steps once per row, so the newest step line decides which step is active.
 * The choosing step shows only once their log has it: a cold start, and a row built from requests or a
 * Watchlist, skip it.
 */
export function personSteps(entries: RunLogEntry[]): PersonStep[] {
  const order: string[] = PERSON_STEPS.map((step) => step.stage);
  const seen = entries.filter((entry) => order.includes(entry.stage));
  const latest = seen.at(-1);
  const activeIndex = latest ? order.indexOf(latest.stage) : -1;
  const chose = seen.some((entry) => entry.stage === "curating");
  return PERSON_STEPS.filter((step) => step.stage !== "curating" || chose).map((step) => {
    const index = order.indexOf(step.stage);
    const state: PersonStepState =
      index < activeIndex ? "done" : index === activeIndex ? "active" : "todo";
    const last = [...seen].reverse().find((entry) => entry.stage === step.stage);
    return {
      stage: step.stage,
      label: step.label,
      state,
      ts: state === "todo" ? undefined : (last?.ts ?? undefined),
      detail:
        state === "active" && latest ? activeDetail(latest.stage, latest.counts ?? {}) : undefined,
    };
  });
}
