/** The Library page's one box, which other parts of the page hand the keyboard back to. */
export const LIBRARY_BOX_ID = "library-search-box";

/** `movie-949`, as the address holds a title. */
export function parseLike(like: string | null): { of: "movie" | "show"; id: number } | null {
  const match = /^(movie|show)-(\d+)$/.exec(like ?? "");
  return match ? { of: match[1] as "movie" | "show", id: Number(match[2]) } : null;
}
