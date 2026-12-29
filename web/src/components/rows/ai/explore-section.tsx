import { useId, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { NumberInput } from "@/components/fields/number-input";
import { DiffCard } from "@/components/rows/ai/ai-diff-card";
import { useReportUnfinished, type ReportUnfinished } from "@/components/rows/ai/use-report-unfinished";
import { QueryBoundary } from "@/components/query-boundary";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ROW_SIZE_MAX } from "@/lib/constants";
import { formatDate } from "@/lib/format";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import {
  toSaveBody,
  useRegenerateUpNext,
  useSaveTheme,
  useSetUpNext,
  useThemeCapabilities,
  useThemeRotation,
} from "@/lib/rows/themes";
import { MAX_BRIEF, THEME_BUILD_FAILED, useThemeBuild } from "@/lib/rows/theme-build";
import type { Collection, CollectionInput, RotationTarget, ThemePreview, ThemeRef } from "@/lib/types";

/** The API's limits on how long a theme lasts (`theme_days`) and on an Explore brief. */
const MIN_DAYS = 1;
const MAX_DAYS = 90;
const DEFAULT_DAYS = 7;
const MAX_EXPLORE_BRIEF = 500;
/** The API's lowest `min_titles`, and where a row newly set to Explore starts. */
const MIN_TITLES_FLOOR = 2;
const DEFAULT_MIN_TITLES = 5;

const PAUSED_REASON = "AI is paused for this row. Resume it below to write or change a theme.";
const NO_AI_REASON = "Add an AI provider in Settings to write themes.";
const NEEDS_KEY_REASON = "Each person’s own theme needs an API key, OpenRouter or your own AI server.";
const MUTED_REASON = "They muted this row, so it isn’t built for them.";

/**
 * Explore on an AI row (#138): keep one theme, or give each person a new one every few days. In Explore,
 * a saved row also shows each person's Up next, with the choice to change it or ask for another.
 * Nothing here is saved by itself except Up next, which is its own button and changes nothing on Plex.
 */
export function ExploreSection({
  input,
  collection,
  onChange,
  onUnfinished,
}: {
  input: CollectionInput;
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  onChange: (patch: Partial<CollectionInput>) => void;
  onUnfinished: ReportUnfinished;
}) {
  const modeName = useId();
  const briefId = useId();
  const daysId = useId();
  const hideId = useId();
  const minId = useId();
  const exploring = input.theme_mode === "explore";
  const capabilities = useThemeCapabilities();
  // An AI plan never writes one person's theme.
  const planOnly = capabilities.data?.ai === false && capabilities.data.plan;
  // Up next only exists once the row is saved as Explore: that is when the rotation starts.
  const rotating = collection !== null && collection.theme_mode === "explore";
  const minTitles = input.min_titles ?? null;
  // A saved number is kept, and so is Off on a row saved as Explore. Any other row starts with the minimum on.
  const chooseExplore = () =>
    onChange({
      theme_mode: "explore",
      min_titles: collection?.min_titles ?? (rotating ? null : DEFAULT_MIN_TITLES),
    });
  // Back to the saved value, so toggling there and back leaves nothing to save.
  const chooseFixed = () => onChange({ theme_mode: "fixed", min_titles: collection?.min_titles ?? null });

  return (
    <section aria-label="Explore" className="space-y-4 border-t pt-4">
      <h3 className="text-sm font-semibold">Themes over time</h3>
      <div role="radiogroup" aria-label="Themes over time" className="space-y-2">
        <label className="flex cursor-pointer items-center gap-2.5 text-sm has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
          <input
            type="radio"
            name={modeName}
            checked={!exploring}
            onChange={chooseFixed}
            className="h-4 w-4 shrink-0 accent-primary focus-visible:outline-none"
          />
          Keep the same theme
        </label>
        <label className="flex cursor-pointer flex-wrap items-center gap-2.5 text-sm has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
          <input
            type="radio"
            name={modeName}
            checked={exploring}
            onChange={chooseExplore}
            className="h-4 w-4 shrink-0 accent-primary focus-visible:outline-none"
          />
          Pick a new theme every few days
        </label>
      </div>

      {exploring && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Label htmlFor={daysId} className="font-normal">
              Days each theme lasts
            </Label>
            <NumberInput
              id={daysId}
              aria-label="Days each theme lasts"
              value={input.theme_days ?? DEFAULT_DAYS}
              min={MIN_DAYS}
              max={MAX_DAYS}
              onCommit={(days) => onChange({ theme_days: days })}
              className="w-24"
            />
            <span>{(input.theme_days ?? DEFAULT_DAYS) === 1 ? "day" : "days"}</span>
          </div>
          <p className="text-sm text-muted-foreground">
            Each person gets a new AI theme each cycle (one AI call per person per change).
          </p>
          {planOnly && (
            <p className="text-sm text-warning">
              {NEEDS_KEY_REASON}{" "}
              <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2">
                Add one in Settings
              </Link>
            </p>
          )}
          <div className="space-y-3">
            <div className="flex items-start justify-between gap-4">
              <Label htmlFor={hideId}>Hide the row when it has too few titles</Label>
              <Switch
                id={hideId}
                checked={minTitles !== null}
                onCheckedChange={(on) => onChange({ min_titles: on ? DEFAULT_MIN_TITLES : null })}
              />
            </div>
            {minTitles !== null && (
              <>
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <Label htmlFor={minId} className="font-normal">
                    Don’t show with fewer than
                  </Label>
                  <NumberInput
                    id={minId}
                    aria-label="Fewest titles the row is shown with"
                    value={minTitles}
                    min={MIN_TITLES_FLOOR}
                    max={ROW_SIZE_MAX}
                    onCommit={(titles) => onChange({ min_titles: titles })}
                    className="w-24"
                  />
                  <span>titles</span>
                </div>
                <p className="text-sm text-muted-foreground">
                  Counted for each person, in each library.
                </p>
              </>
            )}
          </div>
          <div className="space-y-2">
            <Label htmlFor={briefId}>What kinds of lists should it pick? (optional)</Label>
            <Textarea
              id={briefId}
              rows={2}
              maxLength={MAX_EXPLORE_BRIEF}
              value={input.explore_brief}
              onChange={(event) => onChange({ explore_brief: event.target.value })}
              placeholder="Leave blank and each person gets a theme chosen from what they watch."
            />
          </div>
          {rotating ? (
            <Rotation collection={collection} input={input} onUnfinished={onUnfinished} />
          ) : (
            <p className="text-sm text-muted-foreground">
              Save the row to see each person’s lists. Each person’s first list is written overnight.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function Rotation({
  collection,
  input,
  onUnfinished,
}: {
  collection: Collection;
  input: CollectionInput;
  onUnfinished: ReportUnfinished;
}) {
  const rotation = useThemeRotation(collection.id);
  return (
    <QueryBoundary
      query={rotation}
      skeleton={
        <div role="status" aria-label="Reading each person’s themes" className="space-y-3">
          <Skeleton className="h-4 w-1/2" />
          <Skeleton className="h-16 w-full" />
        </div>
      }
      isEmpty={(data) => data.targets.length === 0}
      empty={
        <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
          No one is in this row’s audience yet, so there is nothing to queue.
        </p>
      }
    >
      {(data) => (
        <div className="space-y-3">
          {data.targets.map((target) => (
            <PersonCard
              key={target.user_id}
              target={target}
              collection={collection}
              input={input}
              onUnfinished={onUnfinished}
            />
          ))}
        </div>
      )}
    </QueryBoundary>
  );
}

function PersonCard({
  target,
  collection,
  input,
  onUnfinished,
}: {
  target: RotationTarget;
  collection: Collection;
  input: CollectionInput;
  onUnfinished: ReportUnfinished;
}) {
  const capabilities = useThemeCapabilities();
  const regenerate = useRegenerateUpNext();
  const [editing, setEditing] = useState(false);
  const paused = collection.ai_paused;
  const noAi = capabilities.data?.ai === false;
  const noAiReason = capabilities.data?.plan ? NEEDS_KEY_REASON : NO_AI_REASON;
  const reason = target.muted ? MUTED_REASON : paused ? PAUSED_REASON : noAi ? noAiReason : null;
  const next = target.next;

  return (
    <section aria-label={target.name} className="space-y-3 rounded-lg border bg-elevated p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="text-sm font-semibold">{target.name}</h4>
        {target.muted && <Badge variant="warning">Muted</Badge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {target.current ? `Now: ${label(target.current)}` : "No theme yet"}
      </p>
      {next ? (
        <p className="text-sm">
          Up next: {label(next)}
          {target.next_due_at && ` (starts ${formatDate(target.next_due_at, { dateOnly: true })})`}
        </p>
      ) : target.muted ? null : (
        <p className="text-sm text-muted-foreground">
          Nothing queued yet. The next theme is built a day before it starts.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {next?.theme_id != null && (
          <Button type="button" variant="outline" size="sm" disabled={reason !== null} onClick={() => setEditing(!editing)}>
            Change it
          </Button>
        )}
        <Button
          type="button"
          variant="outline"
          size="sm"
          loading={regenerate.isPending}
          disabled={reason !== null}
          onClick={() => regenerate.mutate({ collectionId: collection.id, userId: target.user_id })}
        >
          Pick another
        </Button>
      </div>
      {reason && <p className="text-sm text-warning">{reason}</p>}
      {!reason && <p className="text-sm text-muted-foreground">Picking another uses your AI provider once.</p>}
      {regenerate.isError && (
        <MutationAlert error={regenerate.error} fallback="Couldn’t pick another theme. Try again." />
      )}
      {editing && next?.theme_id != null && (
        <ChangeIt
          themeId={next.theme_id}
          target={target}
          collection={collection}
          input={input}
          onDone={() => setEditing(false)}
          onUnfinished={onUnfinished}
        />
      )}
      {target.history.length > 0 && (
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted-foreground">Recent themes</p>
          <ul className="space-y-0.5 text-sm">
            {target.history.map((past) => (
              <li key={`${past.theme_id}-${past.started_at}`}>
                {label(past)} <span className="text-muted-foreground">({formatDate(past.started_at, { dateOnly: true })})</span>
              </li>
            ))}
          </ul>
          <p className="text-sm text-muted-foreground">Shortlist won’t pick these again soon.</p>
        </div>
      )}
    </section>
  );
}

function label(theme: ThemeRef): string {
  return theme.emoji ? `${theme.emoji} ${theme.name}` : theme.name;
}

/**
 * Change one person's queued theme in words: ask the AI for the change, see what it would add and remove,
 * and only then save it. The theme is saved first, then Up next is pointed at it, so a failed save never
 * leaves Up next on a theme that wasn't kept.
 */
function ChangeIt({
  themeId,
  target,
  collection,
  input,
  onDone,
  onUnfinished,
}: {
  themeId: number;
  target: RotationTarget;
  collection: Collection;
  input: CollectionInput;
  onDone: () => void;
  onUnfinished: ReportUnfinished;
}) {
  const changeId = useId();
  const [spent, setSpent] = useState(0);
  const builder = useThemeBuild({
    input,
    collectionId: collection.id,
    onSpent: (tokens) => setSpent((total) => total + tokens),
  });
  const saveTheme = useSaveTheme();
  const setUpNext = useSetUpNext();
  const [change, setChange] = useState("");
  const [shown, setShown] = useState<ThemePreview | null>(null);
  useReportUnfinished(change !== "" || shown !== null || builder.isPending, onUnfinished);
  const [problem, setProblem] = useState<{ error: unknown; fallback: string } | null>(null);
  // Refs, because a second press arrives before a render can disable the button.
  const keeping = useRef(false);
  // The preview already saved, and the theme it became: saving it again would count its tokens twice.
  const savedChange = useRef<{ preview: ThemePreview; themeId: number } | null>(null);

  const preview = async () => {
    setProblem(null);
    try {
      setShown(await builder.build({ change, current_theme_id: themeId }));
    } catch (error) {
      setProblem({ error, fallback: THEME_BUILD_FAILED });
    }
  };

  const keep = async (built: ThemePreview) => {
    if (keeping.current) return;
    keeping.current = true;
    setProblem(null);
    try {
      if (savedChange.current?.preview !== built) {
        const saved = await saveTheme.mutateAsync({
          id: themeId,
          body: toSaveBody(
            { draft: built.draft, stats: built.stats, origin: "ai" },
            { tokens: spent, collectionId: collection.id },
          ),
        });
        savedChange.current = { preview: built, themeId: saved.id ?? themeId };
        setSpent(0);
      }
      await setUpNext.mutateAsync({
        collectionId: collection.id,
        userId: target.user_id,
        themeId: savedChange.current.themeId,
      });
      onDone();
    } catch (error) {
      setProblem({ error, fallback: "Couldn’t save the change. Try again." });
    } finally {
      keeping.current = false;
    }
  };

  return (
    <div className="space-y-3 border-t pt-3">
      <div className="space-y-2">
        <Label htmlFor={changeId}>What should change?</Label>
        <Textarea
          id={changeId}
          rows={2}
          maxLength={MAX_BRIEF}
          value={change}
          onChange={(event) => setChange(event.target.value)}
          placeholder="e.g. Shorter films, and nothing before 2000"
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          loading={builder.isPending}
          disabled={!change.trim() || !builder.guidanceReady}
          onClick={() => void preview()}
        >
          Preview the change
        </Button>
        <p className="text-sm text-muted-foreground">
          Uses your AI provider once.
        </p>
      </div>
      {problem && (
        <MutationAlert error={problem.error} fallback={problem.fallback} />
      )}
      {shown?.diff && (
        <DiffCard
          preview={shown}
          diff={shown.diff}
          keepLabel="Use this theme"
          busy={saveTheme.isPending || setUpNext.isPending}
          note={`Saves the changed theme and makes it ${target.name}’s Up next. Nothing changes on Plex until it starts.`}
          onKeep={() => void keep(shown)}
          onDiscard={() => setShown(null)}
        />
      )}
    </div>
  );
}
