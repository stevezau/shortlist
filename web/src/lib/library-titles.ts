import type { LibraryMatch } from "@/lib/types";

/** `movie-949`, as the address holds a title. */
export function parseLike(like: string | null): { of: "movie" | "show"; id: number } | null {
  const match = /^(movie|show)-(\d+)$/.exec(like ?? "");
  return match ? { of: match[1] as "movie" | "show", id: Number(match[2]) } : null;
}

export function withYear(title: LibraryMatch): string {
  // Plex names some shows with their year, such as "V (2009)".
  return title.year && !title.title.endsWith(`(${title.year})`) ? `${title.title} (${title.year})` : title.title;
}
