import { languageName } from "@/lib/requests/request-language";
import type { DisplayNameLookup } from "@/lib/people/user-names";

/** How the on-screen list is ordered: newest activity, best rated, or most-wanted first. */
export type RequestSort = "recent" | "rating" | "demand";

export const SORT_OPTIONS: { value: RequestSort; label: string }[] = [
  { value: "recent", label: "Recent" },
  { value: "rating", label: "Top rated" },
  { value: "demand", label: "Most wanted" },
];

/** A rating floor to hide weaker titles. Every queued title already cleared the request min-rating
 *  gate, so the useful thresholds sit above it — these narrow a crowded inbox to the strongest. */
export const RATING_OPTIONS: { value: string; label: string }[] = [
  { value: "0", label: "Any" },
  { value: "7", label: "7+" },
  { value: "8", label: "8+" },
  { value: "9", label: "9+" },
];

/** A vote-count floor — a high rating on a handful of votes is noise; this keeps only well-attested
 *  titles. */
export const VOTES_OPTIONS: { value: string; label: string }[] = [
  { value: "0", label: "Any" },
  { value: "100", label: "100+" },
  { value: "500", label: "500+" },
  { value: "1000", label: "1k+" },
];

/** The Language filter's "no filter" value. Never a language code: TMDB's are two letters. */
export const ANY_LANGUAGE = "any";

/**
 * The Language filter's choices for one tab: every original language the server found on it, by name,
 * then "Unknown" when some title has none recorded. Unknown is a choice of its own rather than a
 * title that silently matches nothing, so every title on the tab stays reachable through the menu.
 */
export function languageOptions(
  facets: { code: string }[],
): { value: string; label: string }[] {
  const named = facets
    .filter((facet) => facet.code !== "")
    .map((facet) => ({ value: facet.code, label: languageName(facet.code) }))
    .sort((a, b) => a.label.localeCompare(b.label));
  return facets.some((facet) => facet.code === "")
    ? [...named, { value: "", label: "Unknown" }]
    : named;
}

/** One person offered by the "Wanted by" filter, and how many titles on this tab they wanted.
 *  `name` is the Plex username stored in `wanters` — the key everything filters on, so two people
 *  who happen to answer to the same display name stay separate; `label` is what the chip shows.
 *  `count` is how many titles ON THIS TAB they wanted, and 0 means "none here", NOT "none ever" —
 *  which is why the picker shows a count only when there is one. */
export type PersonOption = { name: string; label: string; count: number };

/**
 * Everyone you could filter by: your whole Plex roster, plus anyone named on a title who is no
 * longer on it (someone since removed still explains why a title is in the inbox).
 *
 * Built from the users list as well as the server's counts, so a person with nothing on this tab can
 * still be picked. The counts are the server's, over the whole tab and every other filter, not the
 * page on screen.
 *
 * Sorted by titles on this tab so the people you are most likely to want are at the top, then
 * alphabetically, which is also the order the whole roster falls into once counts run out.
 */
export function peopleOn(
  facets: { username: string; count: number }[],
  nameOf: DisplayNameLookup,
  usernames: string[],
): PersonOption[] {
  const counts = new Map<string, number>();
  for (const name of usernames) counts.set(name, 0);
  for (const facet of facets) counts.set(facet.username, facet.count);
  return [...counts]
    .map(([name, count]) => ({ name, label: nameOf(name), count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}
