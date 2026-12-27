import type { Pick } from "@/lib/types";

/** What each candidate source is called in the UI. Ids come from the engine's `candidate_sources`. */
const SOURCE_LABELS: Record<string, string> = {
  tmdb_similar: "TMDB",
  tmdb_discover: "TMDB (your genres)",
  library_similar: "Your library",
  trakt: "Trakt",
  llm_library: "AI, from your library",
  llm_web: "AI web search",
  ai_similar: "AI matches",
  just_finished: "Just finished",
  cold_start: "Popular on this server",
  season: "Seasonal list",
  theme: "the theme's genres and tags",
  theme_named: "the AI's list",
  history: "Your watch history",
  tmdb_both: "TMDB (similar + your genres)",
};

/**
 * How confident the suggestion was. `affinity` is 0..1: how near the top of the suggesting source's
 * list the title sat, so 1.0 means "the closest match it had" and 0.4 means "it was mentioned".
 *
 * Sources with no ranking of their own (Trakt, the AI sources) always report 1.0 — that is "no
 * ranking information", not "perfect match", which is why nothing here claims a strength for them.
 */
type MatchStrength = "close" | "related" | "loose";

export function matchStrength(affinity: number): MatchStrength {
  if (affinity >= 0.8) return "close";
  if (affinity >= 0.5) return "related";
  return "loose";
}

const STRENGTH_LABELS: Record<MatchStrength, string> = {
  close: "close match",
  related: "related",
  loose: "loosely related",
};

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? source;
}

/**
 * The one-line provenance for a pick: which source suggested it, and — for ranked sources — how
 * strongly. Empty when the pick predates provenance being recorded (pre-0035 rows), so the UI can
 * say nothing rather than imply a match it never measured.
 */
export function provenanceLabel(pick: Pick): string {
  const sources = pick.sources ?? [];
  if (sources.length === 0) return "";
  // Nothing suggested a requested title and there is no ranking to grade: they asked for it.
  if (sources.length === 1 && sources[0] === "requests") return "they asked for it";
  if (sources.length === 1 && sources[0] === "watchlist") return "it's on their watchlist";
  if (sources.length === 1 && sources[0] === "library_similar")
    return pick.seed_title ? `In your library, like ${pick.seed_title}` : "In your library";
  // Both TMDB sources on one pick would read "TMDB (your genres) + TMDB", which looks like a bug.
  const both =
    sources.includes("tmdb_similar") && sources.includes("tmdb_discover");
  // A title the theme named is "from the AI's list"; the generic theme source would only repeat it.
  const named = sources.includes("theme_named");
  const kept = named ? sources.filter((s) => s !== "theme") : sources;
  const shown = both
    ? ["tmdb_both", ...kept.filter((s) => !s.startsWith("tmdb_"))]
    : kept;
  const names = shown.map(sourceLabel).join(" + ");
  // ONLY tmdb_similar ranks its suggestions. tmdb_discover is "popular in genres you like" — it is
  // permanently 1.0, so matching it here would stamp "close match" on every discover pick forever.
  const ranked = sources.includes("tmdb_similar");
  // `== null` on purpose: the server sends `affinity: null` for a pick recorded before provenance
  // existed, never `undefined`. Testing only for `undefined` stamped "loosely related" on every one
  // of those, because `null >= 0.5` is false.
  if (!ranked || pick.affinity == null) return `suggested by ${names}`;
  return `suggested by ${names}, ${STRENGTH_LABELS[matchStrength(pick.affinity)]}`;
}

/**
 * The lines under a pick's poster: why it is here (the API already says it, as the title it was seeded
 * from), then where the suggestion came from. A requested or Watchlist pick has no second line, because
 * its source is its reason.
 */
export function pickExplanation(pick: Pick): { reason: string | null; provenance: string } {
  const sources = pick.sources ?? [];
  if (sources.length === 1 && sources[0] === "requests") return { reason: "They asked for this", provenance: "" };
  if (sources.length === 1 && sources[0] === "watchlist") return { reason: "On their watchlist", provenance: "" };
  // Its provenance names the same title as the reason, so the second line would only repeat it.
  const repeats = sources.length === 1 && sources[0] === "library_similar" && pick.seed_title;
  const provenance = repeats ? "" : provenanceLabel(pick);
  if (sources.includes("history")) return { reason: "Worth another watch", provenance };
  return { reason: pick.seed_title ? `Because you watched ${pick.seed_title}` : null, provenance };
}
