/** The per-library view model for "How we picked" (`pages/run-user-trace.tsx`), and the pure
 *  transform that builds it.
 *
 *  The engine trace is keyed by stage (history/seeds/gathers) with a library NAME on each watch and
 *  seed, and its search sources work per media TYPE (movies vs shows), not per named library. So a
 *  library tab is assembled here: its watches/seeds by name, the sources for its media type, and the
 *  delivered picks whose breakdown targets it. */
import type {
  ColdOrigin,
  Pick,
  RunLibraryBreakdown,
  RunUserTrace,
  RunUserTraceResponse,
  TraceFate,
  TraceRequestOutcome,
  TraceSeed,
  TraceSource,
  TraceWatch,
  TraceWeb,
} from "@/lib/types";

export const EXCLUSIONS_SKIPPED_NOTE =
  "This row's don't-repeat or keep-out rules were set aside in at least one library: following them would have left too few titles to pick from.";

/** One gather's AI web search: what it did, beside its llm_web source row (status and contribution). */
export interface WebSearch {
  trace: TraceWeb | null;
  source: TraceSource | null;
}

export interface LibraryView {
  key: string;
  label: string;
  /** movie | show | both — how this library's candidate SEARCH is scoped (search is per-type). */
  media: string;
  /** The most-recent watches recorded (a bounded sample — the true totals are the counts below). */
  watched: TraceWatch[];
  /** True distinct-title watch totals for this tab's media type(s), NOT the sample length: the
   *  recent sample is time-ordered and can be all TV, so a movie tab may sample only a handful. */
  watchedMovies: number;
  watchedShows: number;
  seeds: TraceSeed[];
  /** Every source EXCEPT llm_web, which is rendered on its own from `web` (it has a richer story than
   *  a contribution count — the web searches and the AI's proposals). */
  sources: TraceSource[];
  /** One AI web search per gather that ran one: two pools have two prompts and cannot be joined. */
  web: WebSearch[];
  discoverGenres: Record<string, string[]>;
  delivered: RunLibraryBreakdown[];
  /** True when search is shared with other libraries of the same media type (be honest about it). */
  sharedSearch: boolean;
}

/** A gather pool is labelled "{media} · {sources}"; it covers a library if its media part overlaps
 *  the library's media types (or is "both"). Blank/legacy pools are treated as covering everything. */
function poolCoversMedia(pool: string, medias: Set<string>): boolean {
  const media = pool.split(" · ")[0]?.trim() ?? "";
  if (!media || media === "both" || medias.size === 0) return true;
  return medias.has(media);
}

/** The sum of two per-key counts, as a new object. */
function addCounts(a: Record<string, number>, b: Record<string, number>): Record<string, number> {
  const sum = { ...a };
  for (const [key, n] of Object.entries(b)) sum[key] = (sum[key] ?? 0) + n;
  return sum;
}

/** Union the same source across gathers into one row, keeping only the per-return rows whose media
 *  belongs to this library, and re-tallying disposition from those rows so the counts match.
 *
 *  The merged source is `failed` only when every gather's was. An `ok` one that still has a `detail`
 *  failed in some gather and not in another. */
function mergeSourcesForMedia(
  sources: TraceSource[],
  medias: Set<string>,
): TraceSource[] {
  const byName = new Map<string, TraceSource>();
  for (const src of sources) {
    const queries = (src.queries ?? [])
      .filter((q) => medias.size === 0 || medias.has(q.media))
      .map((q) => ({ ...q }));
    const existing = byName.get(src.source);
    if (existing) {
      existing.queries = [...(existing.queries ?? []), ...queries];
      existing.contributed += src.contributed;
      if (src.searched) existing.searched = addCounts(existing.searched ?? {}, src.searched);
      existing.detail = existing.detail || src.detail;
      if (src.drawn_from) {
        existing.drawn_from = [...new Set([...(existing.drawn_from ?? []), ...src.drawn_from])];
      }
      if (src.status === "ok") existing.status = "ok";
    } else {
      byName.set(src.source, { ...src, queries });
    }
  }
  // Re-tally disposition from the (possibly filtered) queries so per-tab counts are truthful.
  for (const src of byName.values()) {
    const tally: Record<string, number> = {};
    for (const q of src.queries ?? []) {
      for (const r of q.returned)
        if (r.fate) tally[r.fate] = (tally[r.fate] ?? 0) + 1;
    }
    if (Object.keys(tally).length > 0) src.disposition = tally;
  }
  return [...byName.values()];
}

/** The library tabs a watch or seed belongs on: the library the run recorded, else every delivered
 *  library of its media type, else a media-type heading (a run that recorded no library names). */
function librariesFor(
  item: { library?: string; media: string },
  deliveredMedia: Map<string, Set<string>>,
): string[] {
  if (item.library) return [item.library];
  const delivered = [...deliveredMedia]
    .filter(([, medias]) => medias.has(item.media))
    .map(([label]) => label);
  return delivered.length > 0 ? delivered : [mediaGroupLabel(item.media)];
}

export function buildLibraries(data: RunUserTraceResponse): LibraryView[] {
  const trace: RunUserTrace = data.trace ?? {};
  const watches = trace.history?.recent ?? [];
  // The true distinct-title totals across ALL history, not the length of the recent sample. The
  // sample is time-ordered and bounded, so a heavy TV watcher's movie tab sees only a few recent
  // movie titles — these are what "watched N movies / M shows" should actually report.
  const totalMovies = trace.history?.watched_movies ?? 0;
  const totalShows = trace.history?.watched_shows ?? 0;
  // Exact per-library totals (split by media) when the run recorded them — this distinguishes two
  // libraries of the same media type, which the server-wide per-media total above cannot.
  const byLibrary = trace.history?.watched_by_library;
  const seeds = trace.seeds ?? [];
  const gathers = trace.gathers ?? [];
  const breakdown = data.breakdown ?? [];

  // Which media type each library holds — inferred from its picks, watches and seeds, so we can attach the
  // right (per-type) search sources. A library with only movie watches is a movie library.
  const mediaOf = new Map<string, Set<string>>();
  const note = (label: string, media: string) => {
    if (!label || !media) return;
    const set = mediaOf.get(label) ?? new Set<string>();
    set.add(media);
    mediaOf.set(label, set);
  };
  for (const b of breakdown) {
    for (const p of b.picks) note(b.library_title, p.media_type ?? "");
  }
  for (const item of [...watches, ...seeds]) if (item.library) note(item.library, item.media);

  // A watch or seed with no library of its own goes to a delivered library of its type.
  const delivered = new Set(breakdown.map((b) => b.library_title));
  const deliveredMedia = new Map([...mediaOf].filter(([label]) => delivered.has(label)));
  const libraries = (item: { library?: string; media: string }) => librariesFor(item, deliveredMedia);
  for (const item of [...watches, ...seeds]) {
    if (!item.library) for (const label of libraries(item)) note(label, item.media);
  }

  // Every library name we know about, in a stable first-seen order: delivered rows first (the
  // outcome), then any library that only shows up in watches/seeds.
  const order = [
    ...new Set(
      [...delivered, ...watches.flatMap(libraries), ...seeds.flatMap(libraries)].filter(Boolean),
    ),
  ];

  // How many named libraries share each media type — for the honest "search shared across your movie
  // libraries" note.
  const libsPerMedia = new Map<string, number>();
  for (const [, medias] of mediaOf) {
    for (const m of medias) libsPerMedia.set(m, (libsPerMedia.get(m) ?? 0) + 1);
  }

  return order.map((label) => {
    const medias = mediaOf.get(label) ?? new Set<string>();
    const primaryMedia =
      medias.size === 1 ? ([...medias][0] ?? "both") : "both";
    const libWatches = watches.filter((w) => libraries(w).includes(label));
    const libSeeds = seeds.filter((s) => libraries(s).includes(label));
    // A gather is relevant to this library if its pool covers this library's media type. Union the
    // sources across those gathers, keeping only the per-return rows for this library's media.
    const relevant = gathers.filter((g) => poolCoversMedia(g.pool, medias));
    const merged = mergeSourcesForMedia(
      relevant.flatMap((g) => g.sources ?? []),
      medias,
    );
    // llm_web is pulled OUT of the generic source list: it has its own rich card (the web searches
    // it ran + the titles the AI proposed), so showing it twice — once as a bare "Contributed N"
    // row and once as the detailed card — is the confusing duplication we're removing.
    const sources = merged.filter((s) => s.source !== "llm_web");
    const web = relevant.flatMap((g) => {
      const own = (g.sources ?? []).filter((s) => s.source === "llm_web");
      const source = mergeSourcesForMedia(own, medias)[0] ?? null;
      return g.web || source ? [{ trace: g.web ?? null, source }] : [];
    });
    const discoverGenres: Record<string, string[]> = {};
    for (const g of relevant) {
      for (const [m, names] of Object.entries(g.discover_genres ?? {})) {
        if (medias.size === 0 || medias.has(m)) discoverGenres[m] = names;
      }
    }
    const sharedSearch = [...medias].some(
      (m) => (libsPerMedia.get(m) ?? 0) > 1,
    );
    // The true watched totals belong to this tab's media type(s). A movie-only tab reports the
    // movie total; a "both" tab reports both. These come from the full-history counts, not the
    // bounded recent sample, so a TV-heavy watcher's movie tab no longer reads "4 watched". Prefer
    // the exact per-library split (which distinguishes two same-type libraries); fall back to the
    // server-wide per-media total for runs recorded before per-library totals existed.
    const libTotals = byLibrary?.[label];
    const watchedMovies = libTotals
      ? libTotals.movie
      : medias.size === 0 || medias.has("movie")
        ? totalMovies
        : 0;
    const watchedShows = libTotals
      ? libTotals.show
      : medias.size === 0 || medias.has("show")
        ? totalShows
        : 0;
    return {
      key: label,
      label,
      media: primaryMedia,
      watched: libWatches,
      watchedMovies,
      watchedShows,
      seeds: libSeeds,
      sources,
      web,
      discoverGenres,
      delivered: breakdown.filter((b) => b.library_title === label),
      sharedSearch,
    };
  });
}

// ── Plain-English helpers ─────────────────────────────────────────────────────

/** The titles a cold start was filled from, in words. A run that recorded no origin was popularity.
 *  Each sentence passes its own wording of the popular titles. */
export function coldPool(
  drawnFrom: ColdOrigin[] | undefined,
  popular = "the highest-rated titles on this server",
): string {
  const words = { popular, season: "the season's titles", theme: "the theme's titles" };
  const origins: ColdOrigin[] = drawnFrom?.length ? drawnFrom : ["popular"];
  return origins.map((origin) => words[origin]).join(" and ");
}

/** One sentence saying what we sent a source and what it does — so "TMDB (your genres) · 40 · 4 kept
 * · 4 dropped" reads as a story, not a code. Each source is fed something different: TMDB-similar and
 * Trakt take each recent watch and return look-alikes; TMDB-discover takes the person's top genres
 * (not a title) and returns what's popular in them. */
export function sourceRole(source: string, drawnFrom?: ColdOrigin[]): string {
  switch (source) {
    case "tmdb_similar":
      return "TMDB titles similar to each recent watch above.";
    case "tmdb_discover":
      return "TMDB titles popular in the genres they watch most.";
    case "library_similar":
      return "Titles in your libraries most like each recent watch above.";
    case "trakt":
      return "Trakt titles that people who watched the same titles also watched.";
    case "ai_similar":
      return "Titles the AI chose as matches for each recent watch above, from your libraries.";
    case "just_finished":
      return "The rest of its series, titles like it, and what is popular here, for the newest finished title.";
    case "cold_start":
      return `Little watch history, so ${coldPool(drawnFrom)} were used.`;
    case "season":
      return "The season's titles in your libraries, each weighed by how well it fits what they watch.";
    case "theme":
      return "The theme's titles in your libraries, each weighed by how well it fits what they watch.";
    default:
      return "Candidate titles from this source.";
  }
}

/** Display name of an external search backend, for the run trace's plain-English sentences. */
function backendName(provider: string): string {
  if (provider === "searxng") return "SearXNG";
  return provider === "keenable" ? "Keenable" : "Exa";
}

/** "an Exa" / "a SearXNG" — the article follows the sound of the name, not its spelling. */
function backendWithArticle(provider: string): string {
  const name = backendName(provider);
  return `${name === "Exa" ? "an" : "a"} ${name}`;
}

/** Plain-English description of HOW the AI web search ran, from the mode + whether external searches
 * were recorded. The engine modes (candidates.py): native = the model's own built-in web search;
 * exa/searxng = that external search, then the model ranks; auto = native + one external, unioned.
 *
 * `provider` is what the run RECORDED as the backend that actually ran. It is what distinguishes the
 * two externals under `auto`, where the mode alone cannot — and it is absent on runs recorded before
 * the trace carried it, which is why the fallback is Exa (the only backend that existed then). */
export function webMechanism(
  mode: string,
  hasSearches: boolean,
  provider?: string,
): string {
  if (mode === "native")
    return "The AI model’s own built-in web search proposed titles directly.";
  const name = backendName(provider ?? mode);
  if (mode === "exa" || mode === "searxng" || mode === "keenable" || (hasSearches && mode !== "auto"))
    return `Searched the web with ${name}, then the AI read the results and proposed titles.`;
  if (mode === "auto")
    return hasSearches
      ? `The AI model’s built-in web search and ${backendWithArticle(provider ?? mode)} web search were combined, and the AI proposed titles from both.`
      : "The AI model’s own built-in web search proposed titles directly.";
  return "The AI proposed titles to watch next from a web search.";
}

/** "Watched 598 movies and 40 shows" from the true totals — so a tab whose recent sample is all TV
 *  doesn't read as "4 watched". Only names the media type(s) this tab actually holds. */
export function watchedSummary(lib: LibraryView): string {
  const parts: string[] = [];
  if (lib.watchedMovies > 0)
    parts.push(
      `${lib.watchedMovies.toLocaleString()} movie${lib.watchedMovies === 1 ? "" : "s"}`,
    );
  if (lib.watchedShows > 0)
    parts.push(
      `${lib.watchedShows.toLocaleString()} show${lib.watchedShows === 1 ? "" : "s"}`,
    );
  return parts.length > 0 ? `Watched ${parts.join(" and ")} here` : "";
}

/** "movie" → "Movie", "show" → "Show", "both" → "Movies & shows". */
export function mediaLabel(media: string): string {
  if (media === "movie") return "Movie";
  if (media === "show") return "Show";
  if (media === "both") return "Movies & shows";
  return media;
}

/** Media-type heading when a real library name is unknown (legacy runs). Never wins over a name. */
export function mediaGroupLabel(media: string): string {
  if (media === "movie") return "Movies";
  if (media === "show") return "TV Shows";
  return media || "Other";
}

/** Why a returned title didn't make the shortlist, in plain words. */
export function fateLabel(fate: TraceFate): string {
  switch (fate) {
    case "already_watched":
      return "already watched";
    case "not_in_your_libraries":
      return "not in your libraries";
    case "excluded_genre":
      return "excluded genre";
    case "lost_ranking_cutoff":
      return "lost the ranking cut";
    case "hidden_by_their_restrictions":
      return "hidden by their Plex restrictions";
    case "not_in_season":
      return "not a title for the season";
    case "outside_row_limits":
      return "outside this row's limits";
    case "not_returned":
      return "found by another source";
    default:
      return "";
  }
}

/** What became of one request a Your requests row looked at, in plain words. `windowDays` is the
 *  row's `requests_window_days` when the caller knows it; without it the window is left unnamed. */
export function requestResultLabel(result: string, windowDays?: number): string {
  switch (result) {
    case "in_row":
      return "In the row";
    case "not_on_plex":
      return "Not on Plex yet";
    case "season_not_landed":
      return "That season hasn’t landed";
    case "watched":
      return "Already watched";
    case "too_old":
      return windowDays !== undefined
        ? `Landed more than ${windowDays} days ago`
        : "Landed too long ago";
    case "hidden":
      return "Hidden by their Plex restrictions";
    case "over_size":
      return "Past the row size";
    default:
      return "";
  }
}

/** Where a request was found — Overseerr, the Radarr/Sonarr tag, or both — Overseerr first. */
export function requestFoundInLabel(foundIn: string[]): string {
  const names: string[] = [];
  if (foundIn.includes("overseerr")) names.push("Overseerr");
  if (foundIn.includes("tag")) names.push("tag");
  return names.join(", ");
}

/** One title as the shortlist step shows it: what it is, and the numbers its verdict rested on. */
interface ShortlistTitle {
  tmdb_id: number;
  /** The media type this candidate was judged as. Required for the request lookup, which is keyed
   *  `"<tmdb_id>:<media>"` — a tmdb_id is NOT unique on its own (the DB constraint is the pair). */
  media: string;
  title: string;
  year?: number | null;
  rating?: number | null;
  /** The release-date multiplier applied to it. 1 when the setting was off or the year is unknown. */
  age_weight?: number;
}

/** Titles sharing one fate, biggest group first (after `kept`). */
interface ShortlistGroup {
  fate: TraceFate;
  titles: ShortlistTitle[];
}

/** Every candidate this library saw, grouped by what became of it.
 *
 * Counts alone ("40 candidates survived filtering") are a summary, not a trace: they cannot answer
 * "why isn't X in my row", the question the page exists for. The per-title verdicts (`fate`, plus the
 * `year`/`rating`/`age_weight` it was judged on) are recorded per-seed inside each source; this gathers
 * them into one view.
 *
 * Deduped by tmdb_id, because the pool dedupes by (tmdb_id, media): a title two sources both
 * returned is ONE candidate, and counting it twice would make the totals disagree with the row.
 *
 * Within a group, ordered by the release-date weight applied — highest first — so "what release date
 * did to it" has a visible answer: a 1990 title at x0.10 beside a 2022 one at x0.90 explains an
 * order that otherwise looks arbitrary.
 */
export function shortlistBreakdown(lib: LibraryView): {
  total: number;
  /** True when the trace holds less than the sources returned, so this list cannot claim to be
   *  every candidate.
   *
   *  Deliberately a FLAG, not a total. The obvious "N of M" is not available: `query.total` is one
   *  seed's return count, so summing it counts a title once per seed AND per source that returned
   *  it, while the candidate count dedupes — the two are not comparable, and the sum is inflated
   *  every time two seeds agree. The honest thing the data supports is "some returns were not
   *  recorded", which is exactly what the cap tells us. */
  sampled: boolean;
  groups: ShortlistGroup[];
} {
  const seen = new Map<string, { fate: TraceFate; title: ShortlistTitle }>();
  let sampled = false;
  const sources = [...lib.sources, ...lib.web.flatMap((search) => search.source ?? [])];
  for (const source of sources) {
    for (const query of source.queries ?? []) {
      // A capped return list is the one signal that says this view is partial.
      if ((query.total ?? 0) > (query.returned ?? []).length) sampled = true;
      for (const ret of query.returned ?? []) {
        const key = `${ret.tmdb_id}:${query.media}`;
        if (ret.fate === undefined || seen.has(key)) continue;
        seen.set(key, {
          fate: ret.fate,
          title: {
            tmdb_id: ret.tmdb_id,
            media: query.media,
            title: ret.title,
            year: ret.year,
            rating: ret.rating,
            age_weight: ret.age_weight,
          },
        });
      }
    }
  }

  const byFate = new Map<TraceFate, ShortlistTitle[]>();
  for (const { fate, title } of seen.values()) {
    byFate.set(fate, [...(byFate.get(fate) ?? []), title]);
  }
  const groups = [...byFate.entries()]
    .map(([fate, titles]) => ({
      fate,
      titles: titles.sort((a, b) => (b.age_weight ?? 1) - (a.age_weight ?? 1)),
    }))
    // What survived leads; the rest by how much they cost you, which is what an owner scans for.
    .sort((a, b) =>
      a.fate === "kept" ? -1 : b.fate === "kept" ? 1 : b.titles.length - a.titles.length,
    );
  return { total: seen.size, sampled, groups };
}

/** One delivered pick with the two rotations marked, so the ordering rules are visible rather than
 *  asserted. */
interface OrderingRow {
  pick: Pick;
  /** This rank is where a different SOURCE got its turn (the first fairness pass). */
  newSource: boolean;
  /** ...and where a different watched title got its turn (the second). */
  newSeed: boolean;
}

/** The delivered picks in rank order, each marked with whether it began a new source's or a new
 *  seed's turn.
 *
 * "How we ordered the shortlist" described the algorithm — best score leads, then each source gets a
 * turn, then each watched title does — without ever showing it happening. The claim an owner most
 * wants checked ("a single heavily-watched favourite can't swallow the whole row") is exactly the one
 * prose cannot settle. Every number needed was already on each delivered pick; marking the rotations
 * turns the rank list into the evidence for the paragraph above it.
 */
export function orderingRows(picks: Pick[]): OrderingRow[] {
  const ordered = [...picks].sort((a, b) => a.rank - b.rank);
  let lastSource: string | undefined;
  let lastSeed: string | undefined;
  return ordered.map((pick) => {
    const source = (pick.sources ?? [])[0];
    const seed = pick.seed_title ?? undefined;
    const row = {
      pick,
      newSource: source !== lastSource,
      newSeed: seed !== lastSeed,
    };
    lastSource = source;
    lastSeed = seed;
    return row;
  });
}

/** What became of a wanted-but-missing title, in one readable clause — or null if the request pass
 *  never considered it (requests off, or it never reached the demand pool).
 *
 *  The "not in your libraries" group IS the request pool, so this is the line that connects the two
 *  halves of the product: a title Shortlist wanted, could not deliver, and either asked Radarr/Sonarr
 *  for or deliberately did not. "pending" on its own never answered the only question worth asking —
 *  why didn't this one go? — which is why the engine now keeps the reason it always computed.
 */
export function requestNote(
  outcome: TraceRequestOutcome | undefined,
): string | null {
  if (!outcome) return null;
  // Status first, exclusion only as a qualifier on a title still waiting — matching
  // `RequestOutcomeTag` on the same page. `excluded` is never cleared when a title is later sent or
  // rejected by hand, so testing it first made one title read "requested" in one place and "not
  // requested — on an Arr exclusion list" a few lines away.
  if (outcome.status === "sent")
    return outcome.detail ? `requested: ${outcome.detail}` : "requested";
  if (outcome.status === "rejected")
    return outcome.detail ? `not requested: ${outcome.detail}` : "not requested";
  if (outcome.excluded)
    return outcome.detail && outcome.detail !== "on an Arr exclusion list"
      ? `waiting: on an Arr exclusion list (${outcome.detail})`
      : "waiting: on an Arr exclusion list";
  return outcome.detail
    ? `waiting for approval: ${outcome.detail}`
    : "waiting for approval";
}
