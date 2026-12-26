import { Segmented } from "@/components/fields/segmented";
import { Input } from "@/components/ui/input";
import { dayFromNow, ENDS_OPTIONS, type Ends } from "@/lib/rows/movie-night";

/** "Show the row until": the three usual evenings, or a date within 30 days. */
export function MovieNightEnds({
  ends,
  date,
  onChange,
}: {
  ends: Ends;
  date: string;
  onChange: (ends: Ends, date: string) => void;
}) {
  return (
    <div className="space-y-2">
      <Segmented
        ariaLabel="Show the row until"
        value={ends}
        options={ENDS_OPTIONS}
        onChange={(value) => onChange(value, date)}
      />
      {ends === "date" && (
        <Input
          type="date"
          aria-label="Last evening"
          className="max-w-48"
          value={date}
          min={dayFromNow(0)}
          max={dayFromNow(30)}
          onChange={(event) => onChange(ends, event.target.value)}
        />
      )}
    </div>
  );
}
