import { useId } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useNumberBuffer } from "@/lib/use-number-buffer";

const SEED_WINDOW_MIN = 1;
const SEED_WINDOW_MAX = 20;

/** Clamp to the valid cycle window (matches the API's 1..20 bound). */
function clampSeedWindow(n: number): number {
  if (Number.isNaN(n)) return SEED_WINDOW_MIN;
  return Math.max(SEED_WINDOW_MIN, Math.min(SEED_WINDOW_MAX, Math.round(n)));
}

/** What this row will actually do, in a sentence, for the number currently in the box.
 *
 * The number alone does not say it: "3" could as easily mean "build from 3 watches at once" (which
 * is the neighbouring setting, and the wrong one — see the row editor). Spelling out the behaviour
 * next to the input is what keeps the two apart.
 */
function seedWindowHint(value: number): string {
  return value <= 1
    ? "Always the last thing they finished. The row renames itself when they finish something new."
    : `Cycles through their last ${value} watches, a different one each day, then back to the first.`;
}

/**
 * "Take turns between their last [N] watches": how many recent watches a row cycles between
 * ({@link SEED_WINDOW_MIN}..{@link SEED_WINDOW_MAX}), written as one sentence with the number inline.
 */
export function SeedWindowField({
  value,
  onChange,
  disabled = false,
}: {
  value: number;
  onChange: (count: number) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const suffixId = useId();
  const labelId = useId();
  const buffer = useNumberBuffer(value, (typed) => {
    const next = typed.trim() === "" ? value : clampSeedWindow(Number(typed));
    if (next !== value) onChange(next);
  });

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <Label id={labelId} htmlFor={id}>
          Take turns between their last
        </Label>
        <Input
          id={id}
          aria-labelledby={`${labelId} ${suffixId}`}
          type="number"
          inputMode="numeric"
          min={SEED_WINDOW_MIN}
          max={SEED_WINDOW_MAX}
          disabled={disabled}
          {...buffer}
          className="w-20"
        />
        <span id={suffixId} className="text-sm font-medium">
          watches
        </span>
      </div>
      {/* Disabled, the caller says why instead: what the number would do is beside the point then. */}
      {!disabled && (
        <p className="text-sm text-muted-foreground">{seedWindowHint(value)}</p>
      )}
    </div>
  );
}
