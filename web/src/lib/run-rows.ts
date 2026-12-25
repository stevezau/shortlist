import { plural, people } from "@/lib/format";
import {
  LIBRARY_NAME,
  PLACEHOLDER_EXACT,
  PLACEHOLDER_SPLIT,
  SEASON,
  THEME,
  TOP_SEED,
  USER,
} from "@/lib/placeholders";
import type {
  RunDetail,
  RunPoolCost,
  RunRowCost,
  RunSharedRowResult,
  RunUserResult,
} from "@/lib/types";

/** What a run decided about one row FOR ONE PERSON, before anything was built.
 *
 *  `due` is intent, not outcome — it says the run meant to build the row, and the person's own
 *  `status` says what became of it. A run recorded before this existed has none of these, which is
 *  `null` here and must read as "not recorded", never as "no rows were considered". */
type RowDecision =
  | "due"
  | "not_due"
  | "muted"
  | "not_in_audience"
  | "out_of_season";

export type RunRowPerson = {
  decision: RowDecision | null;
  /** Present only for people still on the Users page — a departed account has no page to link to. */
  userId?: number;
  /**
   * Their whole run result, with `breakdown` and `picks` narrowed to THIS row.
   *
   * Kept as a `RunUserResult` rather than a reduced shape of its own so the row view can render it
   * with the run page's own components — the search-and-filter person list and the formatted picks
   * panel — rather than thinner versions of them.
   */
  result: RunUserResult;
  /** THIS row's own cost, or null on a run recorded before it was measured — which must render as
   *  "not recorded", never as 0s. `duration_ms` includes `blocked_ms`; work time is the difference. */
  cost: RunRowCost | null;
  /**
   * Did this row actually deliver anything to them?
   *
   * `cost` alone cannot answer it. The row timer starts BEFORE the cancel check and before a dead
   * candidate source can bail out, so a row that was never written still records a cost — and a
   * cancelled person then rendered as a green tick beside "0s", which reads as "built instantly".
   *
   * `null` on a legacy run — one that recorded no per-row cost at all. Nothing was measured, which is
   * not the same as nothing happening, and claiming "not built" there would be a worse lie than the
   * tick was. Keyed on the COST rather than on an empty breakdown, because a person whose only row
   * was skipped has an empty breakdown too, and that is precisely the case this exists to catch.
   */
  built: boolean | null;
  /** The person's SHARED setup, repeated on each of their rows because it belongs to none of them.
   *  All AI spend lives here, attributed per pool — never divided between rows. */
  setup: { setup_ms: number; pools: RunPoolCost[] } | null;
};

/** One row as this run built it. Per-person rows carry their people; a shared row carries its result.
 *
 *  Both are rows, and that is the point of grouping this way: a run's unit of work is a ROW, and
 *  presenting it as a list of people left a shared row — which belongs to no person — nowhere to go. */
export type RunRowGroup = {
  slug: string;
  /** The row's name with its placeholders stripped: one stable string for sorting and prose. */
  title: string;
  /** The row's configured name as-is, for the header, where `RowName` marks each placeholder. */
  template: string;
  /** How many people this row still has to get through — 0 once everyone is done. */
  pending: number;
  /** The libraries this row actually delivered to, e.g. ["Movies", "TV Shows"]. */
  libraries: string[];
  kind: "per_person" | "shared";
  people: RunRowPerson[];
  shared: RunSharedRowResult | null;
};

type RunRowsView = {
  /** Rows this run BUILT (or meant to). */
  groups: RunRowGroup[];
  /** Rows that exist but were not part of this run — a scoped run's unselected rows, or a seasonal row
   *  between seasons (`outOfSeason`, present only when true). */
  notInRun: { slug: string; title: string; outOfSeason?: true }[];
};

const DECISIONS = new Set<string>([
  "due",
  "not_due",
  "muted",
  "not_in_audience",
  "out_of_season",
]);

function asDecision(value: unknown): RowDecision | null {
  return typeof value === "string" && DECISIONS.has(value)
    ? (value as RowDecision)
    : null;
}

/** The placeholders a plain name can't simply drop, because they are often all the name there is. */
const STAND_INS: Record<string, string> = { [SEASON]: "seasonal", [THEME]: "AI row" };

/** Raise the first LETTER (an emoji prefix has none): a dropped or replaced leading placeholder leaves
 *  what follows in lower case. */
function capitaliseFirstLetter(name: string): string {
  return name.replace(/^([^\p{L}]*)(\p{Ll})/u, (_, lead: string, letter: string) => lead + letter.toUpperCase());
}

/**
 * A row's own name, without its placeholders.
 *
 * A row is configured as a TEMPLATE — `✨ {library_name} Picked for You` — and renders once per
 * library, so it has as many delivered titles as it has libraries. Using one of them as the row's
 * name picks a winner arbitrarily and hides the rest: a run that built both Movies and TV Shows
 * displayed only "✨ TV Shows Picked for You", which reads as Movies never having run. The libraries
 * belong beside the name as their own field, not inside it.
 *
 * Rendering the raw template instead is no good either — a row that delivered nothing has no
 * rendered title anywhere, and `{library_name}` leaked onto the page. Stripping gives one stable
 * name for the row in every state. A season or theme name reads as a stand-in word, so a row named
 * only by them never comes out blank. Only the engine's own tokens count: other braces are the
 * owner's words and reach Plex as typed.
 */
export function rowDisplayName(name: string): string {
  let stoodIn = false;
  const plain = name
    .split(PLACEHOLDER_SPLIT)
    .map((part) => {
      if (!PLACEHOLDER_EXACT.test(part)) return part;
      const word = STAND_INS[part];
      stoodIn ||= word !== undefined;
      return word ?? " ";
    })
    .join("")
    .replace(/\s+/g, " ")
    .trim();
  return stoodIn ? capitaliseFirstLetter(plain) : plain;
}

/**
 * A row's name as an owner reads it: the template with whatever is known filled in, and plain words
 * for what is not. `{top_seed}` becomes an ellipsis ("Because you watched …") and a missing
 * `{library_name}` simply drops out, re-capitalising what follows ("You've already seen"). `{user}`
 * is the person the page is about; a caller that has none passes a generic word, because dropping it
 * leaves "'S picks". Unlike
 * `RowName` it never draws a token chip, so it is safe in a title that should read as a name.
 */
export function resolveRowName(
  template: string,
  known: { library?: string; topSeed?: string; user?: string } = {},
): string {
  const filled = template
    .replaceAll(LIBRARY_NAME, known.library ?? "")
    .replaceAll(TOP_SEED, known.topSeed ?? "…")
    .replaceAll(USER, known.user ?? "");
  return capitaliseFirstLetter(rowDisplayName(filled));
}

/**
 * Group a run by ROW rather than by person, scoped to the rows the run actually ran.
 *
 * @param run The run detail payload.
 * @param titles Row slug → the row's configured name (template form). The source of a row's
 *   identity; delivered titles are only a fallback for a row no longer in the config.
 * @param idBySlug User slug → id, for deep-linking a person. Someone removed from Plex since the
 *   run will not be in it.
 */
export function groupRunByRow(
  run: RunDetail,
  titles: Record<string, string> = {},
  idBySlug: Map<string, number> = new Map(),
): RunRowsView {
  // A row is IN this run if the run meant to build it for somebody, or actually delivered it.
  // Everything else is a row that merely exists — listing those made a scoped run ("rebuild just
  // this row") look like it had touched rows the operator never selected.
  const ran = new Set<string>();
  const considered = new Set<string>();
  const outOfSeason = new Set<string>();
  const delivered = new Map<string, string>();
  // `stats` is an open blob, so what a running run expects is read defensively rather than typed — a run
  // recorded before these fields existed, or one that has finished, simply has none.
  const stats = (run.stats ?? {}) as {
    expected_rows?: { slug?: string; title?: string; build?: string }[];
  };
  const expected = stats.expected_rows ?? [];
  for (const user of run.users) {
    for (const [slug, decision] of Object.entries(user.rows_considered ?? {})) {
      considered.add(slug);
      if (decision === "due") ran.add(slug);
      if (decision === "out_of_season") outOfSeason.add(slug);
    }
    for (const entry of user.breakdown ?? []) {
      if (!entry.row_slug) continue;
      ran.add(entry.row_slug);
      if (entry.row_title) delivered.set(entry.row_slug, entry.row_title);
    }
  }

  // A row the run expects to build is in it from the start, so that whoever finishes first is filed under
  // it even when nobody reported so far was due for it. Except one somebody found out of season: that is
  // the row's answer for everybody, though muted or out-of-audience people report their own reason first.
  for (const row of expected) {
    if (row?.slug && !outOfSeason.has(row.slug)) ran.add(row.slug);
  }

  const templateFor = (slug: string): string =>
    titles[slug] ?? delivered.get(slug) ?? slug;
  const nameFor = (slug: string): string =>
    rowDisplayName(templateFor(slug)) || slug;

  const groups = new Map<string, RunRowGroup>();
  const ensure = (slug: string, kind: RunRowGroup["kind"]): RunRowGroup => {
    let group = groups.get(slug);
    if (!group) {
      group = {
        slug,
        title: nameFor(slug),
        template: templateFor(slug),
        pending: 0,
        libraries: [],
        kind,
        people: [],
        shared: null,
      };
      groups.set(slug, group);
    }
    return group;
  };

  for (const user of run.users) {
    const decisions = user.rows_considered ?? {};
    const breakdown = user.breakdown ?? [];
    const slugs = new Set<string>(Object.keys(decisions));
    for (const entry of breakdown)
      if (entry.row_slug) slugs.add(entry.row_slug);
    for (const slug of slugs) {
      if (!ran.has(slug)) continue;
      const mine = breakdown.filter((entry) => entry.row_slug === slug);
      ensure(slug, "per_person").people.push({
        decision: asDecision(decisions[slug]),
        userId: idBySlug.get(user.slug),
        // `picks` is the person's list across EVERY row and cannot be split by row (the API does not
        // carry a pick's row), so it is dropped when this row delivered nothing to them — otherwise
        // another row's picks would show under this one.
        //
        // Unless they have NO breakdown at all, which is a legacy run: there is nothing to
        // mis-attribute them to, and blanking them there hid a legacy run's picks completely.
        result: {
          ...user,
          breakdown: mine as RunUserResult["breakdown"],
          picks: mine.length || user.breakdown.length === 0 ? user.picks : [],
        },
        built: user.cost ? mine.length > 0 : null,
        cost: user.cost?.rows?.[slug] ?? null,
        setup: user.cost
          ? { setup_ms: user.cost.setup_ms ?? 0, pools: user.cost.pools ?? [] }
          : null,
      });
    }
  }

  // Libraries, in the order the run delivered them, deduped.
  for (const group of groups.values()) {
    const seen = new Set<string>();
    for (const person of group.people) {
      for (const entry of person.result.breakdown) {
        if (entry.library_title && !seen.has(entry.library_title)) {
          seen.add(entry.library_title);
          group.libraries.push(entry.library_title);
        }
      }
    }
  }

  const shared: RunRowGroup[] = (run.shared_rows ?? []).map((row) => {
    const libraries: string[] = [];
    for (const entry of row.breakdown ?? []) {
      if (entry.library_title && !libraries.includes(entry.library_title)) {
        libraries.push(entry.library_title);
      }
    }
    const template = titles[row.collection_slug] ?? row.row_title ?? "";
    return {
      slug: row.collection_slug,
      pending: 0,
      title: rowDisplayName(template) || row.collection_slug,
      template: template || row.collection_slug,
      libraries,
      kind: "shared" as const,
      people: [],
      shared: row,
    };
  });

  // Rows the run said it would build, drawn even before anyone has finished. `rows_considered` only
  // lands per user AS EACH COMPLETES, so without this a running run had no rows to show at all.
  for (const row of expected) {
    if (!row?.slug || !ran.has(row.slug)) continue;
    const group = ensure(
      row.slug,
      row.build === "shared" ? "shared" : "per_person",
    );
    if (row.title && group.title === row.slug) {
      group.title = rowDisplayName(row.title) || row.slug;
      group.template = row.title;
    }
  }
  // Everyone the run has still to reach, as PENDING, until their own result lands. Without this a
  // per-person row opened mid-run showed "0 succeeded" and an empty list — the run page's whole job
  // is to let you watch it happen. The API sends them among `users`.
  const unreached = run.users.filter((user) => user.status === "pending");
  for (const group of groups.values()) {
    if (group.kind !== "per_person") continue;
    const reported = new Set(group.people.map((person) => person.result.slug));
    for (const user of unreached) {
      if (reported.has(user.slug)) continue;
      group.people.push({
        decision: null,
        userId: idBySlug.get(user.slug),
        cost: null,
        setup: null,
        result: user,
        built: false,
      });
    }
    group.pending = group.people.filter(
      (person) => person.result.status === "pending",
    ).length;
  }

  const notInRun = [...considered]
    .filter((slug) => !ran.has(slug))
    .map((slug) => ({
      slug,
      title: nameFor(slug),
      ...(outOfSeason.has(slug) ? { outOfSeason: true as const } : {}),
    }))
    .sort((a, b) => a.title.localeCompare(b.title));

  const byTitle = (a: RunRowGroup, b: RunRowGroup) =>
    a.title.localeCompare(b.title);
  return {
    // Per-person first, then shared: a shared row is the odd one out on most servers, and burying it
    // between two per-person rows is how it went unnoticed to begin with.
    groups: [...[...groups.values()].sort(byTitle), ...shared.sort(byTitle)],
    notInRun,
  };
}

/** The per-person rows this run put picks in for somebody. A `due` decision is only the intent: a build
 *  that failed, was cancelled or found nothing leaves no breakdown entry with picks. */
export function builtRowSlugs(users: RunUserResult[]): Set<string> {
  const slugs = new Set<string>();
  for (const user of users) {
    for (const entry of user.breakdown ?? []) {
      if (entry.row_slug && entry.picks?.length) slugs.add(entry.row_slug);
    }
  }
  return slugs;
}

/** Counts behind a per-person row's one-line summary. */
export function rowCounts(group: RunRowGroup): {
  people: number;
  built: number;
  failed: number;
  muted: number;
  notInAudience: number;
} {
  const counts = {
    people: group.people.length,
    built: 0,
    failed: 0,
    muted: 0,
    notInAudience: 0,
  };
  for (const person of group.people) {
    if (person.result.status === "pending") continue;
    if (person.result.status === "error") counts.failed += 1;
    else if (person.decision === "muted") counts.muted += 1;
    else if (person.decision === "not_in_audience") counts.notInAudience += 1;
    else if (
      person.result.breakdown.length > 0 ||
      person.result.status === "ok"
    )
      counts.built += 1;
  }
  return counts;
}

/** The line under a row's name: "46 of 46 built", or a shared row's own result. */
export function rowSummary(group: RunRowGroup): string {
  if (group.kind === "shared") {
    const row = group.shared;
    if (!row) return "";
    const picks = row.picks.length;
    const added = row.diff?.added?.length ?? 0;
    const removed = row.diff?.removed?.length ?? 0;
    const parts = [plural(picks, "pick")];
    if (added || removed) parts.push(`+${added} −${removed}`);
    return parts.join(" · ");
  }
  // Mid-run the row is still working through PEOPLE, and who is LEFT is the thing you are watching.
  // Every per-person row shows the same count on purpose: a person's rows are built in one pass and
  // all land together, so there is no per-row progress to report. Saying "people" stops that reading
  // as two rows racing each other.
  //
  // `group.people.length` rather than `rowCounts(group).people` (same number for a real row — see
  // `rowCounts`) because rowCounts also reads each person's `.result.status`/`.decision`, which a
  // pending row that has not finished yet does not need and should not require just to say how many
  // are left.
  if (group.pending > 0) {
    const total = group.people.length;
    return `${total - group.pending} of ${people(total)} done`;
  }
  const c = rowCounts(group);
  const parts = [`${c.built} of ${c.people} built`];
  if (c.failed) parts.push(`${c.failed} failed`);
  if (c.muted) parts.push(`${c.muted} muted`);
  if (c.notInAudience) parts.push(`${c.notInAudience} not in the audience`);
  return parts.join(" · ");
}

/** How long a row took, for its card header — or null when there is no honest number to show.
 *
 *  A shared row is one build and carries its own time. A per-person row is many small builds, and its
 *  card shows a time too, so three row cards on one run never read as two with a figure missing.
 *  Its time is each person's own work on the row added up — the same `duration_ms - blocked_ms` their
 *  line in the person list shows — which at a run's concurrency is more than the wall clock, so the
 *  card labels it as a total. Null while anyone is still pending (a partial sum reads as final) and on
 *  a run that never measured per-row cost. */
export function rowTimeMs(group: RunRowGroup): number | null {
  if (group.kind === "shared") return group.shared?.duration_ms || null;
  if (group.pending > 0) return null;
  let total = 0;
  let measured = false;
  for (const person of group.people) {
    if (!person.cost || person.built === false) continue;
    total += person.cost.duration_ms - person.cost.blocked_ms;
    measured = true;
  }
  return measured ? total : null;
}

/** "Movies · TV Shows", or "" when the row delivered nothing to name. */
export function libraryLabel(group: RunRowGroup): string {
  return group.libraries.join(" · ");
}
