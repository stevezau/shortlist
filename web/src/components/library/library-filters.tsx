import { useQuery } from "@tanstack/react-query";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { api } from "@/lib/api";
import { filtersFrom, type FilterKey, narrows, RATINGS, SORTS } from "@/lib/library-filters";
import { queryKeys } from "@/lib/queries";

/** The filters under the search box. Each change applies at once. */
export function FilterBar({
  params,
  media,
  onChange,
  onClear,
}: {
  params: URLSearchParams;
  media: "movie" | "show" | null;
  onChange: (key: FilterKey, value: string) => void;
  onClear: () => void;
}) {
  const options = useQuery({
    queryKey: queryKeys.libraryFilters(media),
    queryFn: () => api.getLibraryFilters(media),
  });
  const filters = filtersFrom(params);
  const first = options.data?.year_min ?? null;
  const last = options.data?.year_max ?? null;
  const years =
    first === null || last === null ? [] : Array.from({ length: last - first + 1 }, (_, n) => String(last - n));
  const text = (value: number | string | undefined) => (value === undefined ? "" : String(value));
  const plain = (values: string[] | undefined) => (values ?? []).map((value) => ({ value, label: value }));

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <Filter
          label="Rated at least (IMDb)"
          empty="Any"
          value={text(filters.min_rating)}
          options={plain(RATINGS)}
          onChange={(value) => onChange("rating", value)}
        />
        <Filter
          label="Genre"
          empty="Any"
          value={text(filters.genre)}
          options={plain(options.data?.genres)}
          onChange={(value) => onChange("genre", value)}
        />
        <Filter
          label="Age rating"
          empty="Any"
          value={text(filters.age_rating)}
          options={plain(options.data?.age_ratings)}
          onChange={(value) => onChange("age", value)}
        />
        <Filter
          label="Country"
          empty="Any"
          value={text(filters.country)}
          options={plain(options.data?.countries)}
          onChange={(value) => onChange("country", value)}
        />
        {/* Each year list stops at the other one, so the two can't be picked the wrong way round. */}
        <Filter
          label="From year"
          empty="Any"
          value={text(filters.year_from)}
          options={plain(years.filter((year) => Number(year) <= (filters.year_to ?? Infinity)))}
          onChange={(value) => onChange("from", value)}
        />
        <Filter
          label="To year"
          empty="Any"
          value={text(filters.year_to)}
          options={plain(years.filter((year) => Number(year) >= (filters.year_from ?? -Infinity)))}
          onChange={(value) => onChange("to", value)}
        />
        <Filter
          label="Sort by"
          value={filters.sort ?? "best"}
          options={SORTS}
          onChange={(value) => onChange("sort", value === "best" ? "" : value)}
        />
      </div>
      {(narrows(filters) || filters.sort !== undefined) && (
        <Button type="button" variant="ghost" size="sm" className="-ml-3" onClick={onClear}>
          Clear filters
        </Button>
      )}
      {options.data?.rated === 0 && (
        <p className="text-sm text-muted-foreground">Shortlist hasn’t read any IMDb scores yet.</p>
      )}
    </div>
  );
}

function Filter({
  label,
  empty,
  value,
  options,
  onChange,
}: {
  label: string;
  /** The choice that sets nothing, where there is one. */
  empty?: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
}) {
  const id = useId();
  // What the address asks for stays shown, even when films or shows has no such choice.
  const missing = value !== "" && !options.some((option) => option.value === value);
  return (
    <div className="flex min-w-0 flex-col justify-end gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        {empty && <option value="">{empty}</option>}
        {missing && <option value={value}>{value}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </Select>
    </div>
  );
}
