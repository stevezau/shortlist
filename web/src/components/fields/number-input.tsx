import type { InputHTMLAttributes } from "react";

import { Input } from "@/components/ui/input";
import { useNumberBuffer } from "@/lib/hooks/use-number-buffer";

type NumberInputProps = Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "type" | "value" | "onChange" | "onBlur" | "onKeyDown" | "min" | "max" | "step"
> & {
  min: number;
  max?: number;
  /** A committed number is the nearest multiple of this: 1 for whole numbers, 0.1 for one decimal. */
  step?: number;
} & (
    | { optional?: false; value: number; onCommit: (value: number) => void }
    /** A blank box means "none" rather than "keep the number". */
    | { optional: true; value: number | null; onCommit: (value: number | null) => void }
  );

/** The nearest multiple of `step`, without the float dust (73 * 0.1 is 7.300000000000001). */
function snap(n: number, step: number): number {
  return Number((Math.round(n / step) * step).toFixed(String(step).split(".")[1]?.length ?? 0));
}

/**
 * Every number box. What is typed is held until the box is left or Enter is pressed (`useNumberBuffer`),
 * then snapped to `step`, clamped to `min`..`max` and handed up, so a half-typed number is never saved
 * and never rewritten under the cursor. A number typed over itself is handed up too: the screen can still
 * show the value from before the last save, and skipping it would leave the other one saved.
 */
export function NumberInput(props: NumberInputProps) {
  const { min, max = Infinity, step = 1, optional, value, onCommit, ...input } = props;
  const buffer = useNumberBuffer(value, (typed) => {
    const number = typed.trim() === "" ? NaN : Number(typed);
    const next = Number.isFinite(number) ? Math.min(max, Math.max(min, snap(number, step))) : null;
    if (optional) onCommit(next);
    else if (next !== null) onCommit(next);
  });

  return (
    <Input
      inputMode={step < 1 ? "decimal" : "numeric"}
      {...input}
      {...buffer}
      type="number"
      min={min}
      max={props.max}
      step={step}
    />
  );
}
