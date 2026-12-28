import type { LibraryFilters, LibrarySort } from "@/lib/types";

/** The names the filters take in the address. */
const KEYS = ["rating", "genre", "age", "country", "from", "to", "sort"] as const;
export type FilterKey = (typeof KEYS)[number];

export const RATINGS = ["6", "6.5", "7", "7.5", "8", "8.5"];

export const SORTS: { value: LibrarySort; label: string }[] = [
  { value: "best", label: "Sort by best match" },
  { value: "imdb", label: "Sort by IMDb score" },
  { value: "newest", label: "Sort by newest" },
  { value: "added", label: "Sort by recently added" },
  { value: "shortest", label: "Sort by shortest" },
];

/** A number in the address, or nothing when it is missing or outside what the API takes. */
function within(value: string | null, low: number, high: number): number | undefined {
  const number = Number(value || Number.NaN);
  return number >= low && number <= high ? number : undefined;
}

export function filtersFrom(params: URLSearchParams): LibraryFilters {
  const year = (key: FilterKey) => {
    const value = within(params.get(key), 1850, 2200);
    return Number.isInteger(value) ? value : undefined;
  };
  return {
    min_rating: within(params.get("rating"), 0, 10) || undefined,
    genre: params.get("genre") || undefined,
    age_rating: params.get("age") || undefined,
    country: params.get("country") || undefined,
    year_from: year("from"),
    year_to: year("to"),
    sort: SORTS.find((sort) => sort.value !== "best" && sort.value === params.get("sort"))?.value,
  };
}

/** Whether the filters pick titles by themselves. An order alone does not. */
export function narrows({ sort: _sort, ...filters }: LibraryFilters): boolean {
  return Object.values(filters).some((value) => value !== undefined);
}

export function clearFilters(params: URLSearchParams): URLSearchParams {
  const out = new URLSearchParams(params);
  for (const key of KEYS) out.delete(key);
  return out;
}
