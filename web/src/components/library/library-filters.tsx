import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { filtersFrom, type FilterKey, LENGTHS, narrows, RATINGS, SORTS } from "@/lib/library-filters";
import { useLibraryFilters } from "@/lib/queries";
import { selectedClass } from "@/lib/selected";
import { cn } from "@/lib/utils";

const LENGTH_OF = { movie: "Film length", show: "Episode length", both: "Film or episode length" };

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
  const options = useLibraryFilters(media);
  const filters = filtersFrom(params);
  const first = options.data?.year_min ?? null;
  const last = options.data?.year_max ?? null;
  const years =
    first === null || last === null ? [] : Array.from({ length: last - first + 1 }, (_, n) => String(last - n));
  const text = (value: number | string | undefined) => (value === undefined ? "" : String(value));

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-7">
        <Filter
          label="Rated at least (IMDb)"
          empty="Any IMDb score"
          value={text(filters.min_rating)}
          values={RATINGS}
          say={(score) => `IMDb ${score}+`}
          onChange={(value) => onChange("rating", value)}
        />
        <Filter
          label="Genre"
          empty="Any genre"
          value={text(filters.genre)}
          values={options.data?.genres}
          onChange={(value) => onChange("genre", value)}
        />
        <Filter
          label="Age rating"
          empty="Any age rating"
          value={text(filters.age_rating)}
          values={options.data?.age_ratings}
          say={(age) => `Rated ${age}`}
          onChange={(value) => onChange("age", value)}
        />
        <Filter
          label="Country"
          empty="Any country"
          value={text(filters.country)}
          values={options.data?.countries}
          onChange={(value) => onChange("country", value)}
        />
        {/* Each year list stops at the other one, so the two can't be picked the wrong way round. */}
        <Filter
          label="From year"
          empty="From any year"
          value={text(filters.year_from)}
          values={years.filter((year) => Number(year) <= (filters.year_to ?? Infinity))}
          say={(year) => `From ${year}`}
          onChange={(value) => onChange("from", value)}
        />
        <Filter
          label="To year"
          empty="To any year"
          value={text(filters.year_to)}
          values={years.filter((year) => Number(year) >= (filters.year_from ?? -Infinity))}
          say={(year) => `To ${year}`}
          onChange={(value) => onChange("to", value)}
        />
        <Filter
          label={LENGTH_OF[media ?? "both"]}
          empty="Any length"
          value={text(filters.max_minutes)}
          values={LENGTHS}
          say={(minutes) => `Up to ${minutes} min`}
          onChange={(value) => onChange("length", value)}
        />
      </div>
      {(narrows(filters) || filters.sort !== undefined) && (
        <Button type="button" variant="ghost" size="sm" className="-ml-3" onClick={onClear}>
          Clear filters
        </Button>
      )}
      {options.data?.rated === 0 && (
        <p className="text-sm text-muted-foreground">Shortlist hasn’t read any IMDb scores yet. Press Check now to read them.</p>
      )}
    </div>
  );
}

/** The order of the results. `value` is empty for the best match first. */
export function SortBy({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <div className="w-full sm:w-56">
      <Filter
        label="Sort by"
        value={value || "best"}
        values={SORTS.map((sort) => sort.value)}
        say={(chosen) => SORTS.find((sort) => sort.value === chosen)?.label ?? chosen}
        onChange={(next) => onChange(next === "best" ? "" : next)}
      />
    </div>
  );
}

function Filter({
  label,
  empty,
  value,
  values = [],
  say = (choice) => choice,
  onChange,
}: {
  /** What a screen reader calls it: on screen the chosen option says what it filters. */
  label: string;
  /** The choice that sets nothing, where there is one. */
  empty?: string;
  value: string;
  values?: string[];
  /** A choice as the menu shows it. With no label beside the menu, a bare number or letter would say too little. */
  say?: (choice: string) => string;
  onChange: (value: string) => void;
}) {
  // What the address asks for stays shown, even when films or shows has no such choice.
  const missing = value !== "" && !values.includes(value);
  const set = empty ? value !== "" : value !== values[0];
  return (
    <Select
      aria-label={label}
      value={value}
      className={cn("min-w-0", set ? selectedClass : "text-muted-foreground")}
      onChange={(event) => onChange(event.target.value)}
    >
      {empty && <option value="">{empty}</option>}
      {missing && <option value={value}>{say(value)}</option>}
      {values.map((choice) => (
        <option key={choice} value={choice}>
          {say(choice)}
        </option>
      ))}
    </Select>
  );
}
