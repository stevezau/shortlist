import { useId } from "react";

import { NumberInput } from "@/components/fields/number-input";
import { AvoidRows } from "@/components/rows/fields/avoid-rows-field";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select } from "@/components/ui/select";
import type { CollectionInput } from "@/lib/types";

/** What each choice means; null is the usual third, and what a row stores until someone changes it. */
const SHARE_OPTIONS: { label: string; value: number | null }[] = [
  { label: "A little (about a fifth)", value: 0.2 },
  { label: "A third (usual)", value: null },
  { label: "Half", value: 0.5 },
  { label: "Almost everything", value: 0.8 },
];

/** The API's limit on the cooldown, and where switching it on starts. */
const MIN_COOLDOWN = 1;
const MAX_COOLDOWN = 365;
const DEFAULT_COOLDOWN = 30;

/**
 * How an AI row changes between runs (#138): how much of the list is swapped each time, how long a title
 * stays out once shown, and which of the person's other rows it keeps out of. Only an AI row has these.
 * Every control starts at today's behaviour.
 */
export function OverTimeFields({
  input,
  ownSlug,
  onChange,
}: {
  input: Pick<CollectionInput, "refresh_share" | "repeat_cooldown_days" | "avoid_rows">;
  /** The saved row's slug, so it is never offered as a row to keep out of itself; null for a new row. */
  ownSlug: string | null;
  onChange: (patch: Partial<CollectionInput>) => void;
}) {
  const shareId = useId();
  const cooldownId = useId();
  const daysId = useId();
  const share = input.refresh_share;
  const known = SHARE_OPTIONS.some((option) => option.value === share);
  const cooldownOn = input.repeat_cooldown_days !== null;

  return (
    <section aria-label="How the row changes over time" className="space-y-5 border-t pt-4">
      <h3 className="text-sm font-semibold">How the row changes over time</h3>

      <div className="space-y-2">
        <Label htmlFor={shareId}>How much changes each time</Label>
        <Select
          id={shareId}
          value={share === null ? "" : String(share)}
          onChange={(event) => onChange({ refresh_share: event.target.value === "" ? null : Number(event.target.value) })}
        >
          {SHARE_OPTIONS.map((option) => (
            <option key={option.label} value={option.value === null ? "" : String(option.value)}>
              {option.label}
            </option>
          ))}
          {/* A value set through the API that the list doesn't offer is shown, not silently replaced. */}
          {!known && share !== null && <option value={String(share)}>{`About ${Math.round(share * 100)}%`}</option>}
        </Select>
        <p className="text-sm text-muted-foreground">
          Share of titles replaced on each refresh.
        </p>
      </div>

      <div className="space-y-3">
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1">
            <Label htmlFor={cooldownId}>Don’t repeat a title for a while</Label>
            <p className="text-sm text-muted-foreground">
              How long a title stays out once shown. Off by default.
            </p>
          </div>
          <Switch
            id={cooldownId}
            checked={cooldownOn}
            onCheckedChange={(on) => onChange({ repeat_cooldown_days: on ? DEFAULT_COOLDOWN : null })}
          />
        </div>
        {cooldownOn && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Label htmlFor={daysId} className="font-normal">
              Don’t repeat a title for
            </Label>
            <NumberInput
              id={daysId}
              aria-label="Days before a title can repeat"
              value={input.repeat_cooldown_days ?? DEFAULT_COOLDOWN}
              min={MIN_COOLDOWN}
              max={MAX_COOLDOWN}
              onCommit={(days) => onChange({ repeat_cooldown_days: days })}
              className="w-24"
            />
            <span>days</span>
          </div>
        )}
      </div>

      <AvoidRows ownSlug={ownSlug} chosen={input.avoid_rows ?? []} onChange={(rows) => onChange({ avoid_rows: rows })} />
    </section>
  );
}
