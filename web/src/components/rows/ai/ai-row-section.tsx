import { ChevronRight, Loader2, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { DiffCard } from "@/components/rows/ai/ai-diff-card";
import { AiHandEdit } from "@/components/rows/ai/ai-hand-edit";
import { AiPromptsSection } from "@/components/rows/ai/ai-prompts-section";
import { ExploreSection } from "@/components/rows/ai/explore-section";
import { useReportUnfinished, type ReportUnfinished } from "@/components/rows/ai/use-report-unfinished";
import { OverTimeFields } from "@/components/rows/ai/over-time-fields";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ErrorState, QueryBoundary } from "@/components/query-boundary";
import { cn } from "@/lib/utils";
import { formatDate, plural } from "@/lib/format";
import {
  ruleChips,
  savedStats,
  toThemeIn,
  useSetAiPause,
  useTheme,
  useThemeCapabilities,
  withoutRule,
  type PendingTheme,
  type RuleChip,
} from "@/lib/rows/themes";
import { MAX_BRIEF, themeBuildError, useThemeBuild } from "@/lib/rows/theme-build";
import type { Collection, CollectionInput, Theme, ThemePreview, ThemeSaveInput, ThemeStats } from "@/lib/types";

type ThemeIn = ThemeSaveInput["draft"];
/** How many titles the sample shows before "and N more". */
const SAMPLE_SIZE = 12;

const PAUSED_REASON = "AI is paused for this row. Resume it below to write or adjust its list.";

type Counts = Pick<ThemeStats, "named" | "resolved" | "in_library" | "after_rules"> & {
  /** The AI's own titles left in the row; absent on a list saved before it was counted. */
  ai_kept?: number;
  truncated?: boolean;
  runtime_total?: number;
  runtime_checked?: number;
};

/**
 * An AI row's list (#138), in What goes in: describe it, write it with one AI call, adjust it in words, and
 * see what the AI named. Nothing here is saved by itself — the list rides with the row's Save changes — but
 * the AI calls are real and spend tokens, so each says so.
 *
 * Without an AI provider the AI half is gone and the same list is built by hand (`AiHandEdit`).
 */
export function AiRowSection({
  input,
  collection,
  pending,
  tokensSpent,
  onPending,
  onUnfinished,
  onSpent,
  onChange,
  initialBrief,
  writeNow = false,
}: {
  /** What was already typed for a new row on the add-a-row screen. */
  initialBrief?: string;
  /** Write the list from it straight away: the owner pressed Write the list there. */
  writeNow?: boolean;
  input: CollectionInput;
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  /** The list built or edited here and not saved yet. */
  pending: PendingTheme | null;
  /** Tokens this edit has spent on AI calls so far, saved or not. */
  tokensSpent: number;
  onPending: (next: PendingTheme | null) => void;
  onUnfinished: ReportUnfinished;
  onSpent: (tokens: number) => void;
  /** Writes Explore and the over-time controls into the row form. */
  onChange?: (patch: Partial<CollectionInput>) => void;
}) {
  const capabilities = useThemeCapabilities();
  const savedId = collection?.theme_id ?? null;
  const saved = useTheme(savedId);
  // A query that is switched off (a row with no list yet) also reads as pending, so ask for the id too.
  const waitingForSaved = savedId !== null && saved.isPending;
  // Explore and the over-time controls belong to a row that has a theme, saved or built in this editor.
  const hasTheme = savedId !== null || pending !== null;
  const change = onChange ?? (() => undefined);

  return (
    <div className="space-y-5">
      {capabilities.data && (
        <p className="text-sm text-muted-foreground">
          {capabilities.data.ai || capabilities.data.plan
            ? "Describe the row. The AI writes a list of about 60 titles once. Every night Shortlist picks each person’s best matches from it, with no AI."
            : "Choose the genres and titles. Every night Shortlist picks each person’s best matches from them."}
        </p>
      )}
      <QueryBoundary query={capabilities} skeleton={<LoadingList />}>
        {({ ai, plan }) =>
          ai || plan ? (
            <AiHalf
              plan={plan}
              input={input}
              collection={collection}
              saved={saved}
              waitingForSaved={waitingForSaved}
              pending={pending}
              onPending={onPending}
              onUnfinished={onUnfinished}
              onSpent={onSpent}
              initialBrief={initialBrief}
              writeNow={writeNow}
            />
          ) : waitingForSaved ? (
            <LoadingList />
          ) : saved.isError ? (
            <ErrorState error={saved.error} onRetry={() => void saved.refetch()} />
          ) : (
            <AiHandEdit input={input} saved={saved.data ?? null} pending={pending} onPending={onPending} />
          )
        }
      </QueryBoundary>
      {hasTheme && (
        <>
          <ExploreSection input={input} collection={collection} onChange={change} onUnfinished={onUnfinished} />
          <OverTimeFields input={input} ownSlug={collection?.slug ?? null} onChange={change} />
        </>
      )}
      <AdvancedPrompts input={input} onChange={change} />
      <UsageAndPause collection={collection} tokensSpent={tokensSpent} />
    </div>
  );
}

/** The AI's instructions, folded away: most owners never need them, and they are the same data as ever. */
function AdvancedPrompts({
  input,
  onChange,
}: {
  input: CollectionInput;
  onChange: (patch: Partial<CollectionInput>) => void;
}) {
  const capabilities = useThemeCapabilities();
  if (!capabilities.data?.ai && !capabilities.data?.plan) return null;
  return (
    <details className="group rounded-lg border bg-elevated">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded-lg px-4 py-3 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          className="h-4 w-4 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none"
          aria-hidden="true"
        />
        Advanced: how the AI is instructed
      </summary>
      <div className="border-t p-4">
        <AiPromptsSection input={input} set={onChange} />
      </div>
    </details>
  );
}

function LoadingList() {
  return (
    <div role="status" aria-label="Loading the AI row settings" className="space-y-3">
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-9 w-32" />
    </div>
  );
}

function AiHalf({
  input,
  collection,
  saved,
  waitingForSaved,
  pending,
  onPending,
  onUnfinished,
  onSpent,
  initialBrief,
  writeNow,
  plan,
}: {
  initialBrief?: string;
  writeNow: boolean;
  /** A ChatGPT plan writes the list, ahead of any API key. */
  plan: boolean;
  input: CollectionInput;
  collection: Collection | null;
  saved: ReturnType<typeof useTheme>;
  waitingForSaved: boolean;
  pending: PendingTheme | null;
  onPending: (next: PendingTheme | null) => void;
  onUnfinished: ReportUnfinished;
  onSpent: (tokens: number) => void;
}) {
  const briefId = useId();
  const briefHintId = useId();
  const builder = useThemeBuild({ input, collectionId: collection?.id ?? null, onSpent });
  const [typed, setTyped] = useState<string | null>(initialBrief ?? null);
  const [change, setChange] = useState("");
  const [refinement, setRefinement] = useState<ThemePreview | null>(null);
  // Which call failed, so Try again makes it with what the boxes say now.
  const [failed, setFailed] = useState<{ message: string; doing: "build" | "adjust" } | null>(null);
  const [working, setWorking] = useState<"build" | "adjust">("build");

  const savedTheme = saved.data ?? null;
  const shown: Theme | null = pending?.draft ?? savedTheme;
  const brief = typed ?? shown?.brief ?? "";
  const paused = collection?.ai_paused === true;
  useReportUnfinished(
    brief !== (shown?.brief ?? "") || change !== "" || refinement !== null || builder.isPending,
    onUnfinished,
  );

  const run = async (
    request: { brief?: string; change?: string; current_theme_id?: number; current_draft?: ThemeIn },
    then: (p: ThemePreview) => void,
  ) => {
    const doing = request.change !== undefined ? "adjust" : "build";
    setFailed(null);
    setWorking(doing);
    try {
      then(await builder.build(request, savedTheme?.content_hash ?? ""));
    } catch (error) {
      setFailed({ message: themeBuildError(error), doing });
    }
  };

  const build = () =>
    run({ brief }, (preview) => {
      setRefinement(null);
      onPending({ draft: preview.draft, stats: preview.stats, origin: "ai" });
    });

  // An unsaved list is sent whole, so adjusting works before the row is saved; the saved one is read by id.
  const refine = () =>
    run(
      pending ? { change, current_draft: toThemeIn(pending) } : { change, current_theme_id: savedTheme?.id ?? undefined },
      (preview) => setRefinement(preview),
    );

  const buildReason = paused ? PAUSED_REASON : !builder.guidanceReady ? "Loading the default instructions…" : null;
  // Once per visit, whatever the owner types or keeps afterwards.
  const written = useRef(false);
  const canWrite = writeNow && brief.trim() !== "" && buildReason === null;
  useEffect(() => {
    if (!canWrite || written.current) return;
    written.current = true;
    void build();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `build` is new every render; the ref runs this once
  }, [canWrite]);
  const clearRule = (chip: RuleChip) => {
    if (shown === null) return;
    // A proposed change was made from the list that still had the limit, so keeping it would bring it back.
    setRefinement(null);
    // The counts described the list with the limit on, so they are dropped rather than left to mislead.
    onPending({
      draft: { ...shown, rules: withoutRule(shown.rules, chip) },
      stats: null,
      origin: shown.origin === "manual" ? "manual" : "ai",
    });
  };

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <Label htmlFor={briefId}>What should this row be?</Label>
        <Textarea
          id={briefId}
          rows={3}
          maxLength={MAX_BRIEF}
          value={brief}
          onChange={(event) => setTyped(event.target.value)}
          aria-describedby={briefHintId}
          placeholder="e.g. Films with a twist ending that make you want to watch them again"
        />
        <p id={briefHintId} className="text-sm text-muted-foreground">
          Used once, to write the list with your {plan ? "ChatGPT plan" : "AI provider"}. It isn’t shown on Plex.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="button"
            variant="outline"
            onClick={() => void build()}
            loading={builder.isPending}
            disabled={!brief.trim() || buildReason !== null}
          >
            {shown ? "Rewrite the list" : "Write the list"}
          </Button>
        </div>
        {buildReason && <p className="text-sm text-warning">{buildReason}</p>}
      </div>

      {failed && (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-3">
          <p className="text-sm">{failed.message}</p>
          <Button type="button" variant="outline" size="sm" onClick={() => void (failed.doing === "build" ? build() : refine())}>
            Try again
          </Button>
        </div>
      )}

      {builder.isPending && <Working doing={working} />}

      {waitingForSaved && pending === null ? (
        <LoadingList />
      ) : shown === null && !builder.isPending && !saved.isError ? (
        <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
          No list yet. Say what the row should be, then press Write the list.
        </p>
      ) : (
        shown && (
          <ListCard
            theme={shown}
            counts={pending ? pending.stats : savedStats(shown)}
            unsaved={pending !== null}
            rowCoversBoth={input.media === "both"}
            onClearRule={clearRule}
            busy={builder.isPending}
          >
            <AdjustList
              value={change}
              reason={buildReason}
              busy={builder.isPending}
              onChange={setChange}
              onAdjust={() => void refine()}
            />
          </ListCard>
        )
      )}
      {shown && input.theme_mode === "explore" && (
        <p className="text-sm text-muted-foreground">This list is used until each person’s own list is ready.</p>
      )}
      {saved.isError && (
        <ErrorState error={saved.error} onRetry={() => void saved.refetch()} />
      )}

      {refinement?.diff && (
        <DiffCard
          preview={refinement}
          diff={refinement.diff}
          onKeep={() => {
            onPending({ draft: refinement.draft, stats: refinement.stats, origin: "ai" });
            setRefinement(null);
            setChange("");
          }}
          onDiscard={() => setRefinement(null)}
        />
      )}

    </div>
  );
}

/** Say what to change about the list on the card. Works before the row is saved. */
function AdjustList({
  value,
  reason,
  busy,
  onChange,
  onAdjust,
}: {
  value: string;
  /** Why adjusting can't be done right now, or null. */
  reason: string | null;
  busy: boolean;
  onChange: (next: string) => void;
  onAdjust: () => void;
}) {
  const id = useId();
  return (
    <div className="space-y-2 border-t pt-3">
      <Label htmlFor={id}>Adjust the list</Label>
      <Textarea
        id={id}
        rows={2}
        maxLength={MAX_BRIEF}
        value={value}
        disabled={reason !== null}
        onChange={(event) => onChange(event.target.value)}
        placeholder="e.g. Less gore, and more from the last ten years"
      />
      <Button type="button" variant="outline" onClick={onAdjust} loading={busy} disabled={!value.trim() || reason !== null}>
        Adjust the list
      </Button>
      {reason && <p className="text-sm text-warning">{reason}</p>}
      <p className="text-sm text-muted-foreground">
        You see what would be added and removed before anything is kept.
      </p>
    </div>
  );
}

/** What the AI call is doing, for the minutes it can take: a long wait with no words reads as a hang. */
function Working({ doing }: { doing: "build" | "adjust" }) {
  const what = doing === "build" ? "Writing the list" : "Adjusting the list";
  return (
    <div
      role="status"
      aria-label={what}
      className="flex items-start gap-3 rounded-lg border border-dashed p-4 text-sm text-muted-foreground"
    >
      <Loader2 aria-hidden="true" className="mt-0.5 size-4 shrink-0 motion-safe:animate-spin" />
      <p>{what}… this can take a couple of minutes. Keep this page open.</p>
    </div>
  );
}

function ListCard({
  theme,
  counts,
  unsaved,
  rowCoversBoth,
  onClearRule,
  busy,
  children,
}: {
  theme: Theme;
  counts: Counts | null;
  unsaved: boolean;
  rowCoversBoth: boolean;
  onClearRule: (chip: RuleChip) => void;
  /** An AI call is running: its answer would undo a limit removed meanwhile. */
  busy: boolean;
  children?: ReactNode;
}) {
  const rules = ruleChips(theme.rules);
  const sample = theme.picks.slice(0, SAMPLE_SIZE);
  const more = theme.picks.length - sample.length;
  const tagMatches = counts?.ai_kept === undefined ? 0 : Math.max(0, counts.after_rules - counts.ai_kept);
  const only = rowCoversBoth && theme.media.length === 1 ? theme.media[0] : null;
  return (
    <section aria-label="The list" className="space-y-3 rounded-lg border bg-elevated p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">
          {theme.emoji && <span aria-hidden="true">{theme.emoji} </span>}
          {theme.name}
        </h3>
        {unsaved && <Badge variant="warning">Not saved yet</Badge>}
        {theme.origin === "manual" && <Badge variant="secondary">Written by hand</Badge>}
      </div>

      {only && (
        <p className="text-sm text-muted-foreground">
          {only === "movie"
            ? "Films only. The AI named no TV series, so this row stays out of your TV libraries."
            : "TV series only. The AI named no films, so this row stays out of your movie libraries."}
        </p>
      )}
      {theme.topped_up_at && (
        <p className="text-sm text-muted-foreground">
          {`Topped up once on ${formatDate(theme.topped_up_at, { dateOnly: true })}`}
          {theme.stats.topped_up != null &&
            `, ${plural(theme.stats.topped_up, "more title")}`}
        </p>
      )}
      {counts && (
        <dl className={cn("grid gap-3", counts.ai_kept === undefined ? "grid-cols-2" : "grid-cols-3")}>
          <Count label="Named by the AI" value={counts.named} />
          <Count label="Found on TMDB" value={counts.resolved} />
          {counts.ai_kept !== undefined && <Count label="On your server" value={counts.ai_kept} />}
        </dl>
      )}
      {counts?.ai_kept !== undefined && (
        <div className="space-y-0.5 text-sm">
          <p>
            {`${counts.ai_kept} of the AI’s ${plural(counts.named, "title is", "titles are")} on your server.`}
          </p>
          {tagMatches > 0 && <p>{`Plus ${tagMatches} more that match its tags and genres.`}</p>}
        </div>
      )}
      {counts?.truncated && (
        <p role="status" className="text-sm text-warning">
          The AI’s list was cut short; {plural(counts.named, "title")} kept. Rewrite it for a
          fuller list.
        </p>
      )}
      {counts?.runtime_total != null && counts.runtime_checked != null && counts.runtime_checked < counts.runtime_total && (
        <p className="text-sm text-muted-foreground">
          Checked running time for {counts.runtime_checked} of {plural(counts.runtime_total, "title")}; the nightly run checks the
          rest.
        </p>
      )}
      {rules.length > 0 && (
        <ul aria-label="Limits" className="flex flex-wrap gap-1.5">
          {rules.map((rule) => (
            <li key={rule.label}>
              <Badge variant="outline" className="gap-1 pr-1">
                {rule.label}
                <button
                  type="button"
                  aria-label={`Remove limit: ${rule.label}`}
                  onClick={() => onClearRule(rule)}
                  disabled={busy}
                  className="rounded-full p-0.5 hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <X aria-hidden="true" className="size-3" />
                </button>
              </Badge>
            </li>
          ))}
        </ul>
      )}

      {theme.picks.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          The list is made from tags and genres, so its titles are found when the row runs.
        </p>
      ) : (
        <ul aria-label="Sample titles" className="space-y-1.5 text-sm">
          {sample.map((pick) => (
            <li key={`${pick.media}/${pick.tmdb_id}`} className="flex items-start gap-2">
              <Badge variant={pick.origin === "ai" ? "default" : "secondary"} className="mt-0.5 shrink-0">
                {pick.origin === "ai" ? "AI" : "You"}
              </Badge>
              <span className="min-w-0">
                <span className="font-medium">
                  {pick.title}
                  {pick.year ? ` (${pick.year})` : ""}
                </span>
                {pick.reason && <span className="text-muted-foreground">: {pick.reason}</span>}
              </span>
            </li>
          ))}
          {more > 0 && <li className="text-muted-foreground">…and {more} more.</li>}
        </ul>
      )}
      {children}
    </section>
  );
}

function Count({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold">{value}</dd>
    </div>
  );
}

export function UsageAndPause({ collection, tokensSpent }: { collection: Collection | null; tokensSpent: number }) {
  const pause = useSetAiPause();
  const pauseId = useId();
  if (collection === null) {
    return tokensSpent > 0 ? (
      <p className="text-sm text-muted-foreground">
        {tokensSpent.toLocaleString()} tokens used in this edit (not saved).
      </p>
    ) : null;
  }
  // The row's own answer: the mutation resolves only after the rows are refetched, and another tab
  // or an assistant can change it later.
  const paused = collection.ai_paused;
  return (
    <div className="space-y-3 border-t pt-4">
      <p className="text-sm text-muted-foreground">
        Used {collection.ai_tokens.toLocaleString()} tokens on this row
        {tokensSpent > 0 && (
          <span>. {tokensSpent.toLocaleString()} more this edit, not saved yet</span>
        )}
        .
      </p>
      {(collection.theme_id !== null || collection.theme_mode === "agent") && (
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1">
            <Label htmlFor={pauseId}>Pause AI for this row</Label>
            <p className="text-sm text-muted-foreground">
              {collection.theme_mode === "agent"
                ? "Stops AI spending on this row. It keeps its current list."
                : "A paused row keeps picking from its list but won’t spend tokens writing or adjusting one. Takes effect immediately, apart from Save changes."}
            </p>
          </div>
          <Switch
            id={pauseId}
            checked={paused}
            disabled={pause.isPending}
            onCheckedChange={(next) => pause.mutate({ collectionId: collection.id, paused: next })}
          />
        </div>
      )}
      {pause.isError && (
        <MutationAlert error={pause.error} fallback="Couldn’t change this. Try again." />
      )}
    </div>
  );
}
