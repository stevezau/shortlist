import { joinList, people } from "@/lib/format";
import {
  LIBRARY_NAME,
  PLACEHOLDER_EXACT,
  PLACEHOLDER_SPLIT,
  SEASON,
  THEME,
  TOP_SEED,
  USER,
} from "@/lib/placeholders";
import type { RunDetail, RunLibraryBreakdown, RunSharedRowResult, RunUserResult } from "@/lib/types";

/** What a run decided about one row FOR ONE PERSON, before anything was built.
 *
 *  `due` is intent, not outcome — it says the run meant to build the row, and the person's own
 *  `status` says what became of it. A run recorded before this existed has none of these, which is
 *  `null` here and must read as "not recorded", never as "no rows were considered". */
export type RowDecision =
  | "due"
  | "not_due"
  | "muted"
  | "not_in_audience"
  | "out_of_season"
  | "sources_unusable";

/** What each decision reads as when someone got nothing: on their own page, naming the rows, and on the row's,
 *  counting the people. A row lists the people it was due for by name, so it needs no count of them. */
export const DECISION_TEXT: Record<
  RowDecision,
  { forPerson: (rows: string) => string; forRow?: (count: number) => string }
> = {
  due: { forPerson: (rows) => `Not built: ${rows}.` },
  not_due: {
    forPerson: (rows) => `Not due: ${rows}.`,
    forRow: (count) => `Not due for ${people(count)}.`,
  },
  muted: {
    forPerson: (rows) => `Muted for them: ${rows}.`,
    forRow: (count) => `Muted for ${people(count)}.`,
  },
  not_in_audience: {
    forPerson: (rows) => `Not in the audience for ${rows}.`,
    forRow: (count) => `${people(count)} ${count === 1 ? "isn’t" : "aren’t"} in its audience.`,
  },
  sources_unusable: {
    forPerson: (rows) => `Left as it was, because none of its sources can be used: ${rows}.`,
    forRow: (count) => `None of its sources could be used for ${people(count)}, so theirs was left as it was.`,
  },
  out_of_season: {
    forPerson: (rows) => `Out of season: ${rows}.`,
    forRow: (count) => `Out of season for ${people(count)}.`,
  },
};

export type RunRowPerson = {
  decision: RowDecision | null;
  /**
   * Their whole run result, with `breakdown` and `picks` narrowed to THIS row.
   */
  result: RunUserResult;
};

/** One row as this run built it. Per-person rows carry their people; a shared row carries its result.
 *
 *  Both are rows, and that is the point of grouping this way: a run's unit of work is a ROW, and
 *  presenting it as a list of people left a shared row — which belongs to no person — nowhere to go. */
export type RunRowGroup = {
  slug: string;
  /** The row's name with its placeholders stripped: one stable string for sorting and prose. */
  title: string;
  /** The row's configured name as-is, for `RowName` to put its placeholders into words. Where `isNamedByRun`,
   *  it says only "theme" or "season": show `title`. */
  template: string;
  /** How many people this row still has to get through — 0 once everyone is done. */
  pending: number;
  /** The libraries this row actually delivered to, e.g. ["Movies", "TV Shows"]. */
  libraries: string[];
  kind: "per_person" | "shared";
  people: RunRowPerson[];
  shared: RunSharedRowResult | null;
};

export type RunRowsView = {
  /** Rows this run BUILT (or meant to). */
  groups: RunRowGroup[];
  /** Rows that exist but were not part of this run — a scoped run's unselected rows, or a seasonal row
   *  between seasons (`outOfSeason`, present only when true). */
  notInRun: { slug: string; title: string; outOfSeason?: true }[];
};

const DECISIONS = new Set<string>(Object.keys(DECISION_TEXT));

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
  const words = name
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
  const plain = withoutLoneMark(words);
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

/** ": add to your Watchlist" with no library in front of it, or "Al gezien:" with none after it: the mark that
 *  set the library off goes too. */
function withoutLoneMark(name: string): string {
  return name.replace(/^((?:[^\p{L}\p{N}\s:,]+\s+)?)\s*[:,]\s+/u, "$1").replace(/\s*[:,]$/, "");
}

/** A row's template without its `{library_name}`, for a page that names the libraries beside it. The other
 *  placeholders stay, for `RowName` to put into words. */
export function withoutLibrary(template: string): string {
  const plain = withoutLoneMark(template.replaceAll(LIBRARY_NAME, " ").replace(/\s+/g, " ").trim());
  // A placeholder at the front is not a word to capitalise: "{User}" is no longer one.
  return /^[^\p{L}]*\{/u.test(plain) ? plain : capitaliseFirstLetter(plain);
}

/** The name a row was given on Plex, without the library its template put there. */
export function deliveredRowName(
  entry: Pick<RunLibraryBreakdown, "row_title" | "library_title">,
  template: string | undefined,
): string {
  if (!template?.includes(LIBRARY_NAME)) return entry.row_title;
  const plain = withoutLoneMark(entry.row_title.replace(entry.library_title, " ").replace(/\s+/g, " ").trim());
  return capitaliseFirstLetter(plain) || entry.row_title;
}

/** Whether a row's template says nothing until a run fills it in, so the run's own `title` is its name. */
export function isNamedByRun(template: string): boolean {
  return template.includes(THEME) || template.includes(SEASON);
}

/** What a themed or seasonal row was called this time, when everyone got the same name: its template only says
 *  "theme" or "season". Before one has been delivered it is "AI row" or "Seasonal". Null for any other row. */
function namedThisTime(group: RunRowGroup): string | null {
  if (!isNamedByRun(group.template)) return null;
  const entries: { breakdown: RunLibraryBreakdown[] }[] = group.shared
    ? [group.shared]
    : group.people.map((person) => person.result);
  const names = new Set(
    entries.flatMap((one) => one.breakdown.map((entry) => deliveredRowName(entry, group.template))),
  );
  return names.size === 1 ? ([...names][0] ?? group.title) : group.title;
}

/**
 * Group a run by ROW rather than by person, scoped to the rows the run actually ran.
 *
 * @param run The run detail payload.
 * @param titles Row slug → the row's configured name (template form). The source of a row's
 *   identity; delivered titles are only a fallback for a row no longer in the config.
 */
export function groupRunByRow(
  run: RunDetail,
  titles: Record<string, string> = {},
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
      if (decision === "due" || decision === "sources_unusable") ran.add(slug);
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
  const reportedShared = new Set(shared.map((row) => row.slug));
  for (const row of expected) {
    if (!row?.slug || !ran.has(row.slug) || reportedShared.has(row.slug)) continue;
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
        result: user,
      });
    }
    group.pending = group.people.filter(
      (person) => person.result.status === "pending",
    ).length;
  }

  for (const group of [...groups.values(), ...shared]) {
    const name = namedThisTime(group);
    if (name !== null) group.title = name;
  }

  const notInRun = [...considered]
    .filter((slug) => !ran.has(slug))
    .map((slug) => ({
      slug,
      // It delivered nothing, so there is no watched title to put in a "Like …" name.
      title: resolveRowName(templateFor(slug)) || slug,
      ...(outOfSeason.has(slug) ? { outOfSeason: true as const } : {}),
    }))
    .sort((a, b) => a.title.localeCompare(b.title));

  // Shared rows last: they belong to nobody, so they are the odd ones out. Within each, the owner's own order.
  const order = Object.keys(titles);
  const place = (group: RunRowGroup) => (order.includes(group.slug) ? order.indexOf(group.slug) : order.length);
  return {
    groups: [...groups.values(), ...shared].sort(
      (a, b) =>
        Number(a.kind === "shared") - Number(b.kind === "shared") ||
        place(a) - place(b) ||
        a.title.localeCompare(b.title),
    ),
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

/** How many titles a run put into these rows that were not there before. */
export function newTitles(entries: RunLibraryBreakdown[]): number {
  return entries.reduce((total, entry) => total + entry.added.length, 0);
}

/** Whether a row is meant for this person. Until the run has reached them, nobody knows that it is not. */
export function isFor(person: RunRowPerson): boolean {
  return person.decision === null || person.decision === "due" || person.decision === "sources_unusable";
}

/** What a per-person row did for the people it is for. Anyone it is not for is in `leftOut`, by reason, and
 *  is not one of its `people`. */
export function rowCounts(group: RunRowGroup): {
  people: number;
  built: number;
  failed: number;
  added: number;
  leftOut: Map<RowDecision, number>;
} {
  const counts = { people: 0, built: 0, failed: 0, added: 0, leftOut: new Map<RowDecision, number>() };
  for (const { decision, result } of group.people) {
    if (decision && decision !== "due") {
      counts.leftOut.set(decision, (counts.leftOut.get(decision) ?? 0) + 1);
      if (decision !== "sources_unusable") continue;
    }
    counts.people += 1;
    if (result.status === "error") counts.failed += 1;
    else if (result.breakdown.length > 0) counts.built += 1;
    counts.added += newTitles(result.breakdown);
  }
  return counts;
}

/** The line under a row's name: who it was built for, and in which libraries. */
export function rowSummary(group: RunRowGroup, running: boolean): string {
  const where = group.libraries.length > 0 ? `, in ${joinList(group.libraries)}` : "";
  if (group.kind === "shared") {
    if (group.shared) return `Shared${where}`;
    return running ? "Shared, builds after everyone’s own rows" : "Shared, not built";
  }
  const counts = rowCounts(group);
  if (running && group.pending > 0) {
    // Who the row is for is only known once each person has been reached, so there is no total to count to.
    if (counts.built > 0) return `Built for ${people(counts.built)} so far${where}`;
    return counts.failed > 0 ? "Not built for anyone yet" : "Waiting to start";
  }
  const who = counts.built === counts.people ? people(counts.people) : `${counts.built} of ${people(counts.people)}`;
  return `${who}${where}`;
}
