import type { ReactNode } from "react";

import { NumberField } from "@/components/fields/number-field";
import { ROW_SIZE_MAX, ROW_SIZE_MIN } from "@/lib/constants";

/** A free row-size picker: any whole number of titles from {@link ROW_SIZE_MIN} to `max`. */
export function RowSizeField({
  value,
  onChange,
  max = ROW_SIZE_MAX,
  label = "How many titles",
  hint = `${ROW_SIZE_MIN} to ${max} titles.`,
  presets,
  action,
}: {
  value: number;
  onChange: (size: number) => void;
  /** The most this row may hold: more on a watchlist or requests row (`maxRowSize`). */
  max?: number;
  label?: string;
  hint?: string;
  /** Optional quick choices; the free number field always remains available. */
  presets?: readonly number[];
  /** Sits at the end of the caption's line. */
  action?: ReactNode;
}) {
  return (
    <NumberField
      value={value}
      onChange={onChange}
      min={ROW_SIZE_MIN}
      max={max}
      unit="titles"
      label={label}
      fallbackLabel={label}
      hint={hint}
      presets={presets}
      action={action}
      presetLabel={(size) => `${size} titles`}
    />
  );
}
