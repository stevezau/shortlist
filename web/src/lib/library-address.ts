import { type FilterKey, filtersFrom } from "@/lib/library-filters";
import type { Media } from "@/lib/library-media";
import { describeSearch, readQuery } from "@/lib/library-query";
import { AGENT_PROMPT_MAX, AGENT_PROMPT_MIN } from "@/lib/rows/agent";
import type { LibraryFilterOptions } from "@/lib/types";

/** What a Library search can set in the address besides its words. */
export type AddressKey = FilterKey | "media";

/** Films, shows or both. */
export function mediaIn(params: URLSearchParams): Media {
  const chosen = params.get("media");
  return chosen === "movie" || chosen === "show" ? chosen : "both";
}

/** What was typed, which the box goes on showing. `q` holds the words left to search for once filters are read. */
export function saidIn(params: URLSearchParams): string {
  return params.get("say") ?? params.get("q") ?? "";
}

/** The search itself, to tell whether an AI's answer (`run`) is still about it. An order, or a look at the titles
 *  like one, leaves it the same search. */
export function searchedIn(params: URLSearchParams): string {
  const out = new URLSearchParams(params);
  for (const key of ["run", "sort", "like", "of"]) out.delete(key);
  out.sort();
  return out.toString();
}

/** The search as a request for an AI: the words as typed, with the filters picked from a menu. Once a filter read from
 *  the words is taken off or changed they no longer say what is searched for, so it is put in words instead. Films or
 *  shows is left out: that goes beside the request. */
export function requestIn(params: URLSearchParams, options: LibraryFilterOptions | undefined): string {
  const said = saidIn(params);
  const words = params.get("q") ?? "";
  const read = readQuery(said, options ?? { genres: [], age_ratings: [], countries: [] });
  const picked = new URLSearchParams(params);
  for (const key of Object.keys(read.filters)) picked.delete(key);
  const asTyped =
    read.words === words && Object.entries(read.filters).every(([key, value]) => params.get(key) === value);
  const request = asTyped
    ? describeSearch(said, filtersFrom(picked), null)
    : describeSearch(words, filtersFrom(params), null);
  // The API refuses a shorter request, and "funny" is enough to go on.
  return (request.length < AGENT_PROMPT_MIN ? `Something to watch: ${request}` : request).slice(0, AGENT_PROMPT_MAX);
}

/** Each filter that is set, in the words the AI's own tags use, with the address keys that taking it off clears. */
export function filterTags(params: URLSearchParams): { name: string; keys: AddressKey[] }[] {
  const { genre, country, age_rating: age, min_rating: rating, max_minutes: minutes, ...rest } = filtersFrom(params);
  const { year_from: from, year_to: to } = rest;
  const media = mediaIn(params);
  const years =
    from !== undefined && to !== undefined
      ? from === to
        ? String(from)
        : `${from} to ${to}`
      : from !== undefined
        ? `${from} or later`
        : to !== undefined && `${to} or earlier`;
  const tags: [string | false | undefined, AddressKey[]][] = [
    [media === "movie" ? "Films" : media === "show" && "Shows", ["media"]],
    [genre, ["genre"]],
    [country && `From ${country}`, ["country"]],
    [age && `Rated ${age}`, ["age"]],
    [years, ["from", "to"]],
    [rating !== undefined && `IMDb ${rating} or higher`, ["rating"]],
    [minutes !== undefined && `${minutes} minutes or shorter`, ["length"]],
  ];
  return tags.flatMap(([name, keys]) => (name ? [{ name, keys }] : []));
}
