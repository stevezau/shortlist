import { type ReactNode, useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { selectedClass } from "@/lib/selected";
import { cn } from "@/lib/utils";

/** A captioned whole-number field with its unit and optional quick choices: row size, seed budget, recent
 *  count and the history mix. */
export function NumberField({
  value,
  onChange,
  min,
  max,
  unit,
  label,
  fallbackLabel,
  hint,
  presets,
  presetLabel,
  action,
}: {
  value: number;
  onChange: (next: number) => void;
  min: number;
  max: number;
  /** Word after the input ("titles", "watches"). */
  unit: string;
  /** Caption above the input. Pass "" when the surrounding block already renders one — an
   *  `InheritableField` does, and rendering both printed the same heading twice. */
  label: string;
  /** Accessible name used only when `label` is suppressed: an aria-label WINS over a <label>, so
   *  setting it unconditionally would override a caller's own caption. */
  fallbackLabel: string;
  hint?: string;
  /** Optional quick choices; the free number field always remains available. */
  presets?: readonly number[];
  presetLabel?: (preset: number) => string;
  /** Sits at the end of the caption's line. */
  action?: ReactNode;
}) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      {label ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Label htmlFor={id}>{label}</Label>
          {action}
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {presets?.map((preset) => (
          <Button
            key={preset}
            type="button"
            variant="outline"
            aria-label={presetLabel?.(preset)}
            aria-pressed={value === preset}
            className={cn("min-w-12", value === preset && selectedClass)}
            onClick={() => onChange(preset)}
          >
            {preset}
          </Button>
        ))}
        <NumberInput
          id={id}
          aria-label={label ? undefined : fallbackLabel}
          min={min}
          max={max}
          value={value}
          onCommit={onChange}
          className="w-24"
        />
        <span className="text-sm text-muted-foreground">{unit}</span>
      </div>
      {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}
