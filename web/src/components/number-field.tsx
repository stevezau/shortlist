import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { selectedClass } from "@/lib/selected";
import { useNumberBuffer } from "@/lib/use-number-buffer";
import { cn } from "@/lib/utils";

/**
 * A whole-number field shared by the row-size, seed-budget and recent-count pickers. A value can be
 * cleared and retyped without the field fighting the user (`useNumberBuffer`), and only a clamped
 * whole number is pushed up.
 */
export function NumberField({
  value,
  onChange,
  min,
  max,
  unit,
  label,
  fallbackLabel,
  fallback = min,
  hint,
  presets,
  presetLabel,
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
  /** What an unparseable entry (e.g. "e") becomes. */
  fallback?: number;
  hint?: string;
  /** Optional quick choices; the free number field always remains available. */
  presets?: readonly number[];
  presetLabel?: (preset: number) => string;
}) {
  const id = useId();
  const clamp = (n: number) => (Number.isFinite(n) ? Math.max(min, Math.min(max, Math.round(n))) : fallback);
  const buffer = useNumberBuffer(value, (typed) => {
    const next = typed.trim() === "" ? value : clamp(Number(typed));
    if (next !== value) onChange(next);
  });

  return (
    <div className="space-y-1.5">
      {label ? <Label htmlFor={id}>{label}</Label> : null}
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
        <Input
          id={id}
          aria-label={label ? undefined : fallbackLabel}
          type="number"
          inputMode="numeric"
          min={min}
          max={max}
          {...buffer}
          className="w-24"
        />
        <span className="text-sm text-muted-foreground">{unit}</span>
      </div>
      {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
}
