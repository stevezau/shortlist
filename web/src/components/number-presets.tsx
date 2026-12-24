import { useId, useState } from "react";

import { SettingsNumberField } from "@/components/settings/number-field";
import { Button } from "@/components/ui/button";
import { selectedClass, unselectedClass } from "@/lib/selected";

/** One preset chip: the stored number and the label shown on it (e.g. 0 → "All", 45 → "45s"). */
interface NumberPreset {
  value: number;
  label: string;
}

/**
 * A row of preset chips with a "Custom…" escape hatch — the same segmented look as {@link Segmented},
 * but any value outside the presets is allowed via a number input. The chip for the current value is
 * active; if the stored value matches no preset (or the owner picks "Custom…"), the input shows and
 * carries it. Used for the power-user knobs (Plex timeout, Runs kept, Run concurrency) where the
 * presets cover the common cases but an operator may need an exact figure the boxes don't offer.
 */
export function NumberPresets({
  value,
  presets,
  onChange,
  min,
  max,
  step = 1,
  unit,
  ariaLabel,
}: {
  value: number;
  presets: NumberPreset[];
  onChange: (value: number) => void;
  min: number;
  max: number;
  step?: number;
  /** Appended after the input (e.g. "seconds") so the custom field reads in the same unit as a chip. */
  unit?: string;
  ariaLabel: string;
}) {
  const matchesPreset = presets.some((p) => p.value === value);
  // "Custom" is sticky: once opened it stays open even while the typed value happens to equal a
  // preset, so a half-typed number doesn't yank the input away. A value that arrives already
  // off-preset (loaded from the server) opens it too.
  const [customOpened, setCustom] = useState(!matchesPreset);
  // Derived, not synced by an effect: the panel is open if the user opened it OR the value simply
  // isn't a preset. That's the same "sticky" behaviour the effect gave, minus the extra render
  // pass — and it can't drift out of sync with `value` the way mirrored state can.
  const custom = customOpened || !matchesPreset;
  const inputId = useId();

  return (
    <div role="group" aria-label={ariaLabel} className="space-y-2">
      <div className="flex flex-wrap gap-2">
        {presets.map((preset) => (
          <Button
            key={preset.value}
            type="button"
            size="sm"
            variant="outline"
            className={!custom && value === preset.value ? selectedClass : unselectedClass}
            aria-pressed={!custom && value === preset.value}
            onClick={() => {
              setCustom(false);
              onChange(preset.value);
            }}
          >
            {preset.label}
          </Button>
        ))}
        <Button
          type="button"
          size="sm"
          variant="outline"
          className={custom ? selectedClass : unselectedClass}
          aria-pressed={custom}
          onClick={() => setCustom(true)}
        >
          Custom…
        </Button>
      </div>
      {custom && (
        <div className="flex items-center gap-2">
          {/* Commits on blur or Enter: a half-typed number saved to a retention box would delete
              history on the next prune. */}
          <SettingsNumberField
            id={inputId}
            aria-label={`${ariaLabel} (custom value)`}
            className="w-28"
            value={value}
            min={min}
            max={max}
            step={step}
            onCommit={onChange}
          />
          {unit && (
            <span className="text-sm text-muted-foreground">{unit}</span>
          )}
        </div>
      )}
    </div>
  );
}
