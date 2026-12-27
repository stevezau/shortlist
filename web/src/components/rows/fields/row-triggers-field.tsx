import { useId, useState } from "react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { ErrorState } from "@/components/query-boundary";
import { rowLibraries } from "@/components/rows/row-facts";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useLibraries } from "@/lib/queries";
import { isFinishedRow } from "@/lib/rows/row-kinds";
import {
  defaultGap,
  dueLine,
  eventsFor,
  gapOptions,
  refreshLine,
  triggerGenres,
  useRowRefreshes,
} from "@/lib/rows/triggers";
import { selectedClass, unselectedClass } from "@/lib/selected";
import type { CollectionInput, RowTrigger } from "@/lib/types";
import { cn } from "@/lib/utils";

type Filters = Pick<RowTrigger, "genres" | "genre_rule" | "libraries" | "any_library" | "in_row">;
type GenreMode = "any" | "only" | "except";
type LibraryMode = "own" | "choose" | "any";

const NO_FILTERS: Filters = { genres: [], genre_rule: "only", libraries: [], any_library: false, in_row: false };

/** A wrapped set of on/off chips. The caption is read out; the control above already shows it. */
function Chips({
  legend,
  options,
  picked,
  onToggle,
}: {
  legend: string;
  options: readonly { value: string; label: string }[];
  picked: readonly string[];
  onToggle: (value: string) => void;
}) {
  return (
    <fieldset className="min-w-0 space-y-2">
      <legend className="sr-only">{legend}</legend>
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
              {dueLine(refresh) && <span className="block text-xs">{dueLine(refresh)}</span>}
              {refresh.reason && <span className="block text-xs">{refresh.reason}</span>}
              {refresh.run_id !== null && (
                <Link to={`/runs/${refresh.run_id}`} className="block w-fit text-xs underline underline-offset-2 hover:text-foreground">
                  See the run
                </Link>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * Refresh this row soon after someone in its audience finishes something. One set of filters covers every
 * event ticked.
 */
export function RowTriggersField({
  input,
  set,
  rowId,
  seedNamed = false,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row, whose past refreshes are listed; null for a row not saved yet. */
  rowId: number | null;
  /** The row is named after a title they watched, so it follows one side at a time already. */
  seedNamed?: boolean;
}) {
  const id = useId();
  const libraries = useLibraries();
  const triggers = input.triggers ?? [];
  const on = triggers.length > 0;
  const offered = eventsFor(input.media);
  const events = triggers.map((trigger) => trigger.event as string);
  const first = triggers[0];
  const filters: Filters = first
    ? {
        genres: first.genres ?? [],
        genre_rule: first.genre_rule,
        libraries: first.libraries ?? [],
        any_library: first.any_library,
        in_row: first.in_row,
      }
    : NO_FILTERS;
  const genres = filters.genres ?? [];
  const libraryKeys = filters.libraries ?? [];
  const gap = input.trigger_gap_minutes ?? defaultGap(input);
  // Held here because "Only these" and "Choose" with nothing picked are not saved: the server would read
  // them as any genre and the row's own libraries, which is how the row reopens.
  const [genreMode, setGenreMode] = useState<GenreMode>(() => (genres.length > 0 ? filters.genre_rule : "any"));
  const [libraryMode, setLibraryMode] = useState<LibraryMode>(() =>
    filters.any_library ? "any" : libraryKeys.length > 0 ? "choose" : "own",
  );
  // A picked library the row no longer builds in stays listed, so it can be unticked.
  const choices = [
    ...rowLibraries(input, libraries.data ?? []),
    ...(libraries.data ?? []).filter(
      (library) => libraryKeys.includes(library.key) && !rowLibraries(input, [library]).length,
    ),
  ];
  const oneSideEach = input.media === "both" && input.theme_mode !== "agent" && !isFinishedRow(input) && !seedNamed;

  const write = (nextEvents: readonly string[], next: Partial<Filters> = {}) =>
    set({
      triggers: offered
        .filter(({ event }) => nextEvents.includes(event))
        .map(({ event }) => ({ ...filters, ...next, event })),
    });

  const turn = (next: boolean) => {
    setGenreMode("any");
    setLibraryMode("own");
    const usual = offered.map((one) => one.event).filter((event) => event === "finished_film" || event === "finished_show");
    write(next ? usual : [], NO_FILTERS);
  };

  return (
    <div className="space-y-4 border-t pt-4">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <Label htmlFor={`${id}-on`}>Refresh when someone watches</Label>
          <p className="text-sm text-muted-foreground">
            Changes this row soon after someone in its audience finishes something.
          </p>
        </div>
        <Switch id={`${id}-on`} checked={on} onCheckedChange={turn} />
      </div>
      {on && (
        <>
          <fieldset className="min-w-0 space-y-2">
            <legend className="text-sm font-medium">When they finish</legend>
            <Chips
              legend="Events"
              options={offered.map(({ event, label }) => ({ value: event, label }))}
              picked={events}
              onToggle={(event) => write(toggled(events, event))}
            />
          </fieldset>
          <div className="space-y-2">
            <Segmented<GenreMode>
              legend="Genres"
              value={genreMode}
              onChange={(mode) => {
                setGenreMode(mode);
                const kept = mode === "any" ? [] : genres;
                write(events, { genres: kept, genre_rule: mode === "any" || kept.length === 0 ? "only" : mode });
              }}
              options={[
                { value: "any", label: "Any genre" },
                { value: "only", label: "Only these" },
                { value: "except", label: "All except these" },
              ]}
            />
            {genreMode !== "any" && (
              <>
                <Chips
                  legend="Which genres"
                  options={triggerGenres(input.media, genres).map((genre) => ({ value: genre, label: genre }))}
                  picked={genres}
                  onToggle={(genre) => {
                    const next = toggled(genres, genre);
                    write(events, { genres: next, genre_rule: next.length === 0 ? "only" : genreMode });
                  }}
                />
                {genres.length === 0 && <p className="text-sm text-warning">Pick at least one.</p>}
              </>
            )}
          </div>
          <div className="space-y-2">
            <Segmented<LibraryMode>
              legend="From"
              value={libraryMode}
              onChange={(mode) => {
                setLibraryMode(mode);
                write(events, { any_library: mode === "any", libraries: mode === "choose" ? libraryKeys : [] });
              }}
              options={[
                { value: "own", label: "This row’s libraries" },
                { value: "choose", label: "Choose" },
                { value: "any", label: "Any library" },
              ]}
            />
            {libraryMode === "choose" && (
              <>
                {libraries.isError && (
                  <ErrorState compact error={libraries.error} onRetry={() => void libraries.refetch()} />
                )}
                <Chips
                  legend="Which libraries"
                  options={choices.map((library) => ({ value: library.key, label: library.title }))}
                  picked={libraryKeys}
                  onToggle={(key) => write(events, { libraries: toggled(libraryKeys, key) })}
                />
                {libraryKeys.length === 0 && <p className="text-sm text-warning">Pick at least one.</p>}
              </>
            )}
          </div>
          <div className="flex items-center justify-between gap-4">
            <Label htmlFor={`${id}-in-row`}>Only if it was in this row</Label>
            <Switch id={`${id}-in-row`} checked={filters.in_row} onCheckedChange={(in_row) => write(events, { in_row })} />
          </div>
          <Segmented
            legend="At most once every"
            value={String(gap)}
            onChange={(minutes) => set({ trigger_gap_minutes: Number(minutes) })}
            options={gapOptions(gap, input.build === "shared").map((option) => ({ value: String(option.minutes), label: option.label }))}
          />
          {input.theme_mode === "agent" && (
            <p className="text-sm text-muted-foreground">
              {input.agent_scope === "everyone"
                ? "Each refresh makes a new AI list and uses tokens."
                : "Each refresh makes a new AI list for that person and uses tokens."}
            </p>
          )}
          {oneSideEach && (
            <p className="text-sm text-muted-foreground">
              A film updates only the film side of this row, and a show only the show side.
            </p>
          )}
        </>
      )}
      {on && rowId !== null && <LastRefreshes rowId={rowId} />}
    </div>
  );
}
