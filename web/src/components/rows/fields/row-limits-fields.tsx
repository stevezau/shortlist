import { useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { Label } from "@/components/ui/label";
import type { CollectionInput } from "@/lib/types";
import { MAX_RUNTIME_MINUTES, MAX_TITLE_YEAR, MIN_TITLE_YEAR } from "@/lib/constants";

/**
 * Length, release-year and rating limits for a row (`max_runtime`, `min_year`/`max_year`,
 * `min_rating`). They have no server-wide default, so each is simply off while blank.
 */
export function RowLimitsFields({
  input,
  set,
  note = null,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** Said after "Leave a box blank for no limit." */
  note?: string | null;
}) {
  const runtimeId = useId();
  const yearsId = useId();
  const ratingId = useId();
  const yearsBackwards =
    input.min_year !== null &&
    input.max_year !== null &&
    input.min_year > input.max_year;

  return (
    <div data-setting="limits" className="space-y-4 border-t pt-4">
      <p className="text-sm text-muted-foreground">
        Leave a box blank for no limit.
        {note && ` ${note}`}
      </p>
      {/* A title the server doesn’t have has no length on file. */}
      {!input.trailer_row && (
        <div className="space-y-1.5">
          <Label htmlFor={runtimeId}>Longest it can run (minutes)</Label>
          <NumberInput
            optional
            id={runtimeId}
            aria-label="Longest it can run (minutes)"
            value={input.max_runtime}
            onCommit={(max_runtime) => set({ max_runtime })}
            min={1}
            max={MAX_RUNTIME_MINUTES}
            placeholder="No limit"
            className="w-28"
          />
        </div>
      )}
      <div className="space-y-1.5" role="group" aria-labelledby={yearsId}>
        <Label id={yearsId}>Released between</Label>
        <div className="flex items-center gap-2">
          <NumberInput
            optional
            aria-label="Released from year"
            value={input.min_year}
            onCommit={(min_year) => set({ min_year })}
            min={MIN_TITLE_YEAR}
            max={MAX_TITLE_YEAR}
            placeholder="No limit"
            className="w-28"
          />
          <span className="text-sm text-muted-foreground">and</span>
          <NumberInput
            optional
            aria-label="Released up to year"
            value={input.max_year}
            onCommit={(max_year) => set({ max_year })}
            min={MIN_TITLE_YEAR}
            max={MAX_TITLE_YEAR}
            placeholder="No limit"
            className="w-28"
          />
        </div>
        {yearsBackwards ? (
          <p role="alert" className="text-sm text-destructive-text">
            The first year can&rsquo;t be later than the last year.
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            Fill in one end or both.
          </p>
        )}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={ratingId}>Lowest rating (out of 10)</Label>
        <NumberInput
          optional
          id={ratingId}
          aria-label="Lowest rating (out of 10)"
          value={input.min_rating}
          onCommit={(min_rating) => set({ min_rating })}
          min={0}
          max={10}
          step={0.1}
          placeholder="No limit"
          className="w-28"
        />
      </div>
    </div>
  );
}
