import { useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ROW_SIZE_MAX } from "@/lib/constants";

/** The API's lowest `min_titles`, and where switching it on starts. */
const MIN_TITLES_FLOOR = 2;
export const DEFAULT_MIN_TITLES = 5;

/** The fewest titles a row is shown with; null is off. */
export function MinTitlesField({ value, onChange }: { value: number | null; onChange: (value: number | null) => void }) {
  const hideId = useId();
  const minId = useId();
  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-4">
        <Label htmlFor={hideId}>Hide the row when it has too few titles</Label>
        <Switch
          id={hideId}
          checked={value !== null}
          onCheckedChange={(on) => onChange(on ? DEFAULT_MIN_TITLES : null)}
        />
      </div>
      {value !== null && (
        <>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Label htmlFor={minId} className="font-normal">
              Don’t show with fewer than
            </Label>
            <NumberInput
              id={minId}
              aria-label="Fewest titles the row is shown with"
              value={value}
              min={MIN_TITLES_FLOOR}
              max={ROW_SIZE_MAX}
              onCommit={onChange}
              className="w-24"
            />
            <span>titles</span>
          </div>
          <p className="text-sm text-muted-foreground">Counted for each person, in each library.</p>
        </>
      )}
    </div>
  );
}
