import { MAX_RUNTIME_MINUTES } from "@/lib/constants";
import type { LibraryFilters, LibrarySort } from "@/lib/types";

/** The names the filters take in the address. */
export const FILTER_KEYS = ["rating", "genre", "age", "country", "from", "to", "length", "sort"] as const;
export type FilterKey = (typeof FILTER_KEYS)[number];

export const RATINGS = ["6", "6.5", "7", "7.5", "8", "8.5"];

/** Longest film, or longest usual episode of a show, in minutes. */
export const LENGTHS = ["30", "45", "60", "90", "120", "150"];

export const SORTS: { value: LibrarySort; label: string }[] = [
  { value: "best", label: "Best match first" },
  { value: "imdb", label: "Highest IMDb score first" },
  { value: "newest", label: "Newest first" },
  { value: "added", label: "Recently added first" },
  { value: "shortest", label: "Shortest first" },
];

/** A number in the address, or nothing when it is missing or outside what the API takes. */
function within(value: string | null, low: number, high: number): number | undefined {
  const number = Number(value || Number.NaN);
  return number >= low && number <= high ? number : undefined;
}

export function filtersFrom(params: URLSearchParams): LibraryFilters {
  const whole = (key: FilterKey, low: number, high: number) => {
    const value = within(params.get(key), low, high);
    return Number.isInteger(value) ? value : undefined;
  };
  return {
    min_rating: within(params.get("rating"), 0, 10) || undefined,
    genre: params.get("genre") || undefined,
    age_rating: params.get("age") || undefined,
    country: params.get("country") || undefined,
    year_from: whole("from", 1850, 2200),
    year_to: whole("to", 1850, 2200),
    max_minutes: whole("length", 1, MAX_RUNTIME_MINUTES),
    sort: SORTS.find((sort) => sort.value !== "best" && sort.value === params.get("sort"))?.value,
  };
}

/** Whether the filters pick titles by themselves. An order alone does not. */
export function narrows({ sort: _sort, ...filters }: LibraryFilters): boolean {
  return Object.values(filters).some((value) => value !== undefined);
}
