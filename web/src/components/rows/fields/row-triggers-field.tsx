import { useId, type ReactNode } from "react";

import { Segmented } from "@/components/fields/segmented";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useLibraries } from "@/lib/queries";
import {
  defaultGap,
  gapOptions,
  refreshLine,
  TRIGGER_EVENTS,
  TRIGGER_GENRES,
  useRowRefreshes,
} from "@/lib/rows/triggers";
import { selectedClass, unselectedClass } from "@/lib/selected";
import type { CollectionInput, RowTrigger } from "@/lib/types";
import { cn } from "@/lib/utils";

/** A wrapped set of on/off chips under one caption. */
function Chips({
  legend,
  hint,
  options,
  picked,
  onToggle,
}: {
  legend: string;
  hint?: ReactNode;
  options: readonly { value: string; label: string }[];
  picked: readonly string[];
  onToggle: (value: string) => void;
}) {
  return (
    <fieldset className="min-w-0 space-y-2">
      <legend className="text-sm font-medium">{legend}</legend>
      {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
      <div className="flex flex-wrap gap-2">
        {options.map((option) => (
          <Button
            key={option.value}
            type="button"
            size="sm"
            variant="outline"
            aria-pressed={picked.includes(option.value)}
            onClick={() => onToggle(option.value)}
            className={cn(picked.includes(option.value) ? selectedClass : unselectedClass)}
          >
            {option.label}
          </Button>
        ))}
      </div>
    </fieldset>
  );
}

function toggled(list: readonly string[], value: string): string[] {
  return list.includes(value) ? list.filter((one) => one !== value) : [...list, value];
}

function LastRefreshes({ rowId }: { rowId: number }) {
  const query = useRowRefreshes(rowId);
  const headingId = useId();
  if (query.isError) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  if (!query.data) return null;
  return (
    <section aria-labelledby={headingId} className="space-y-1">
      <h3 id={headingId} className="text-sm font-medium">
        Last refreshes
      </h3>
      {query.data.refreshes.length === 0 ? (
        <p className="text-sm text-muted-foreground">None yet.</p>
      ) : (
        <ul className="space-y-1 text-sm text-muted-foreground">
          {query.data.refreshes.slice(0, 5).map((refresh) => (
            <li key={refresh.id} className="[overflow-wrap:anywhere]">
              {refreshLine(refresh)}
              {refresh.reason && <span className="block text-xs">{refresh.reason}</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * Refresh this row soon after someone in its audience finishes something. One set of genres and libraries
 * covers every event ticked.
 */
export function RowTriggersField({
  input,
  set,
  rowId,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row, whose past refreshes are listed; null for a row not saved yet. */
  rowId: number | null;
}) {
  const id = useId();
  const libraries = useLibraries();
  const triggers = input.triggers ?? [];
  const on = triggers.length > 0;
  const events = triggers.map((trigger) => trigger.event);
  const genres = triggers[0]?.genres ?? [];
  const libraryKeys = triggers[0]?.libraries ?? [];
  const gap = input.trigger_gap_minutes ?? defaultGap(input);

  const write = (nextEvents: readonly string[], nextGenres: string[], nextLibraries: string[]) =>
    set({
      triggers: TRIGGER_EVENTS.filter(({ event }) => nextEvents.includes(event)).map(({ event }) => ({
        event: event as RowTrigger["event"],
        genres: nextGenres,
        libraries: nextLibraries,
      })),
    });

  return (
    <div className="space-y-4 border-t pt-4">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <Label htmlFor={`${id}-on`}>Refresh when someone watches</Label>
          <p className="text-sm text-muted-foreground">
            Changes this row soon after someone in its audience finishes something.
          </p>
        </div>
        <Switch
          id={`${id}-on`}
          checked={on}
          onCheckedChange={(next) => write(next ? ["finished_film", "finished_show"] : [], [], [])}
        />
      </div>
      {on && (
        <>
          <Chips
            legend="Event"
            options={TRIGGER_EVENTS.map(({ event, label }) => ({ value: event, label }))}
            picked={events}
            onToggle={(event) => write(toggled(events, event), genres, libraryKeys)}
          />
          <Chips
            legend="Genres"
            hint={genres.length === 0 ? "Any genre." : undefined}
            options={TRIGGER_GENRES.map((genre) => ({ value: genre, label: genre }))}
            picked={genres}
            onToggle={(genre) => write(events, toggled(genres, genre), libraryKeys)}
          />
          {libraries.data && libraries.data.length > 0 && (
            <Chips
              legend="Libraries"
              hint={libraryKeys.length === 0 ? "Any library." : undefined}
              options={libraries.data.map((library) => ({ value: library.key, label: library.title }))}
              picked={libraryKeys}
              onToggle={(key) => write(events, genres, toggled(libraryKeys, key))}
            />
          )}
          <Segmented
            legend="At most once every"
            value={String(gap)}
            onChange={(minutes) => set({ trigger_gap_minutes: Number(minutes) })}
            options={gapOptions(gap, input.build === "shared").map((option) => ({ value: String(option.minutes), label: option.label }))}
          />
        </>
      )}
      {on && rowId !== null && <LastRefreshes rowId={rowId} />}
    </div>
  );
}
