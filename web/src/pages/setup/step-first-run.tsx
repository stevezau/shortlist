import { useMutation } from "@tanstack/react-query";
import {
  ArrowRight,
  CircleSlash,
  Loader2,
  Play,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";

import { NextSteps } from "@/components/guide/next-steps";
import { MutationAlert } from "@/components/mutation-alert";
import { RunPrivacyCallout } from "@/components/runs/run-privacy-callout";
import { hasPrivacyWarning, nameList, privacyWarnings } from "@/lib/runs/run-privacy";
import { ErrorState, QueryBoundary } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { TitlePoster } from "@/components/title-poster";
import { errorBucket, friendlyError } from "@/lib/runs/run-format";
import { runOutcome } from "@/lib/runs/run-outcome";
import { runHealth } from "@/lib/runs/run-status";
import type { RunFinishedEvent } from "@/lib/types";
import { api } from "@/lib/api";
import { describeCron } from "@/lib/cron";
import { blankInput } from "@/lib/rows/collections";
import { useRun, useUsers } from "@/lib/queries";
import { describeCounts, isTerminalStage, RUN_STAGES, STAGE_LABELS } from "@/lib/runs/run-stages";
import { TOTAL_STEPS } from "@/lib/wizard";
import { useSSE } from "@/lib/sse";
import type { Pick, RunUserStageEvent, User } from "@/lib/types";
import { cn } from "@/lib/utils";

import type { StepProps } from "./step-props";
import { displayNameLookup, personName } from "@/lib/people/user-names";
import { profileBlocksRows } from "@/lib/people/user-state";
import { onlyTheOwner } from "@/lib/rows/placement";
import { formatDuration, plural, people } from "@/lib/format";

/**
 * Each title once: it can be in several of a person's rows, or in two libraries. Without a year two titles can
 * share a name, so those are told apart by their Plex id.
 */
function oncePerTitle(picks: Pick[]): Pick[] {
  const byTitle = new Map(picks.map((pick) => [pick.year ? `${pick.title} (${pick.year})` : pick.rating_key, pick]));
  return [...byTitle.values()];
}

/** What each stage's counts mean, phrased for humans. The queue position is left out, and so is the row:
 *  a new install has one, and the engine sends its short internal name. */
function countsLine(counts: Record<string, number | string>): string {
  const { position: _position, row: _row, ...rest } = counts;
  return describeCounts(rest);
}

/** When a new install's row updates by itself: finishing setup gives it the schedule every new row starts with. */
const REFRESHES = `Shortlist looks for new titles every night at ${describeCron(blankInput().schedule).split(" at ")[1]}`;

/** Whether the first run builds a row for this person. */
const getsRow = (user: User) => user.enabled && !profileBlocksRows(user);

interface UserProgress {
  stage: string;
  counts: Record<string, number | string>;
  reason?: string | null;
}

function StageTrail({ stage }: { stage: string }) {
  const activeIndex = RUN_STAGES.indexOf(stage as (typeof RUN_STAGES)[number]);
  const done = stage === "done";
  return (
    <div className="flex items-center gap-1" aria-hidden="true">
      {RUN_STAGES.map((name, i) => (
        <span
          key={name}
          title={STAGE_LABELS[name]}
          className={cn(
            "h-1.5 w-6 rounded-full transition-colors",
            done || i < activeIndex
              ? "bg-foreground/40"
              : i === activeIndex
                ? "animate-pulse bg-foreground"
                : "bg-muted",
          )}
        />
      ))}
    </div>
  );
}

function ProgressCard({
  user,
  progress,
  runFinished,
  picks,
  privacyFlagged,
}: {
  user: User;
  progress: UserProgress | undefined;
  runFinished: boolean;
  picks: Pick[];
  privacyFlagged: boolean;
}) {
  const stage = progress?.stage;
  const terminal = isTerminalStage(stage);
  const active = !!progress && stage !== "queued" && !terminal && !runFinished;

  let detail: string;
  if (!progress || stage === "queued") {
    const position = progress?.counts.position;
    detail = runFinished
      ? privacyFlagged
        ? "no row. See the privacy note below."
        : "not recorded for this person. Check the run details."
      : `queued${position ? ` (#${position} in line)` : ""}`;
  } else if (stage === "done" || stage === "cold_start") {
    const picks = progress.counts.picks ?? 0;
    const seconds = progress.counts.seconds;
    detail = !picks && progress.reason ? progress.reason : `${stage === "cold_start" ? `row built from popular titles: ${plural(Number(picks), "pick")}` : `row built: ${plural(Number(picks), "pick")}`}${seconds ? ` in ${seconds}s` : ""}`;
  } else if (stage === "skipped") {
    // The engine says WHY (no per-person row enabled, not in an audience, muted…). The old copy
    // hardcoded one of those reasons and stated it as fact for all of them (issue #3).
    detail = progress?.reason
      ? `skipped: ${progress.reason.charAt(0).toLowerCase()}${progress.reason.slice(1)}`
      : "skipped: no row was due for them in this run";
  } else if (stage === "error") {
    detail = !runFinished
      ? "failed. The rest of the run continues; details are on the Runs page."
      : `failed. ${progress.reason ? `${progress.reason} See` : "Details are on"} the Runs page.`;
  } else {
    // The candidate counts explain how picks are found, which nobody setting up has to know.
    const line = stage === "candidates" ? "" : countsLine(progress.counts);
    detail = `${stage === "candidates" ? "finding titles they might like" : (STAGE_LABELS[stage ?? ""] ?? stage)}${line ? `: ${line}` : ""}`;
  }

  return (
    <div className="space-y-3 p-4">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <p className="font-medium">{personName(user)}</p>
            {active && <StageTrail stage={stage ?? ""} />}
          </div>
          <p
            title={detail}
            className={cn(
              "text-sm break-words",
              stage === "error" ? "text-destructive-text" : "text-muted-foreground",
            )}
          >
            {detail}
          </p>
        </div>
        {stage === "skipped" && (
          <CircleSlash
            className="h-4 w-4 shrink-0 text-muted-foreground"
            aria-hidden="true"
          />
        )}
        {stage === "error" && (
          <TriangleAlert
            className="h-4 w-4 shrink-0 text-destructive-text"
            aria-hidden="true"
          />
        )}
        {active && (
          <Loader2
            className="h-4 w-4 shrink-0 animate-spin text-primary"
            aria-hidden="true"
          />
        )}
      </div>
      {/* The owner never otherwise sees a pick during setup: a strip of what each person got is the
          proof the run did something. Posters come from the owner's own Plex via the pick proxy. */}
      {runFinished && picks.length > 0 && (
        <div className="grid grid-cols-6 gap-2" data-testid={`picks-${user.slug}`}>
          {oncePerTitle(picks).slice(0, 6).map((pick) => (
            <TitlePoster
              key={`${pick.rank}-${pick.rating_key}`}
              ratingKey={pick.rating_key}
              className="h-auto w-full sm:h-auto sm:w-full aspect-[2/3]"
            />
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * Step 7 — fire the first real run and stream per-user progress via SSE.
 * Every user card walks the pipeline stages live
 * (queued → history → candidates → curating → delivering → done), and the
 * owner can leave at any point — the run keeps going server-side.
 */
export function StepFirstRun({ data, update, complete, setHeader }: StepProps) {
  const usersQuery = useUsers();
  const willGetRow = (usersQuery.data ?? []).filter(getsRow);
  const [progress, setProgress] = useState<Record<string, UserProgress>>({});
  const [eventStatus, setFinishedStatus] = useState<
    RunFinishedEvent["status"] | null
  >(null);
  const [eventError, setFinishedError] = useState<string | null>(null);

  const run = useMutation({
    mutationFn: async () => {
      const on = (await api.listCollections()).filter((row) => row.enabled);
      // A run makes an AI row's first list only when it names the row.
      const named = on.some((row) => row.theme_mode === "agent");
      return api.startRun(named ? { collection_ids: on.map((row) => row.id) } : {});
    },
    onMutate: () => {
      setProgress({});
      setFinishedStatus(null);
      setFinishedError(null);
    },
    onSuccess: (result) => update({ first_run_id: result.run_id }),
  });
  // Every way out of the wizard goes through this: a server that refuses to finish setup says why here,
  // and nothing navigates away.
  const finish = useMutation({ mutationFn: (to?: string) => complete(to) });
  const runId = run.data?.run_id ?? data.first_run_id;
  const savedRun = useRun(runId ?? 0, runId !== undefined);
  const storedStatus = savedRun.data?.status;
  const finishedStatus = eventStatus ?? (storedStatus === "ok" || storedStatus === "error" || storedStatus === "aborted" ? storedStatus : null);
  const finishedError = eventError ?? savedRun.data?.error;
  const recordedProgress: Record<string, UserProgress> = {};
  const recordedPicks: Record<string, Pick[]> = {};
  for (const person of savedRun.data?.users ?? []) {
    recordedPicks[person.slug] = person.picks;
    if (person.status === "pending") continue; // still waiting: the live stage says so better
    recordedProgress[person.slug] = {
      stage: person.status === "ok" ? "done" : person.status,
      counts: { picks: person.picks.length, ...(person.duration_ms ? { seconds: Math.round(person.duration_ms / 1000) } : {}) },
      reason: person.error ? errorBucket(person.error) : person.reason,
    };
  }
  // Stored terminal results are authoritative after a reconnect; live stages fill the in-flight gaps.
  const userProgress = (user: User) => {
    const recorded = recordedProgress[user.slug];
    return recorded && isTerminalStage(recorded.stage)
      ? recorded : progress[user.slug] ?? progress[user.username] ?? recorded;
  };

  useSSE({
    onReconnect: () => {
      if (runId !== undefined) void savedRun.refetch();
    },
    onRunUserStage: (event: RunUserStageEvent) => {
      if (event.run_id !== runId) return;
      setProgress((current) => ({ ...current, [event.user]: { stage: event.stage, counts: event.counts ?? {}, reason: event.reason ?? null } }));
    },
    onRunFinished: (event) => {
      if (event.run_id !== runId) return;
      setFinishedStatus(event.status);
      setFinishedError(event.error ?? null);
      void savedRun.refetch();
    },
  });

  const started = runId !== undefined;
  const finished = finishedStatus !== null;
  const outcome = finishedStatus === null ? null : runOutcome(finishedStatus);
  const failed = outcome === "failed";
  const stopped = outcome === "stopped";
  // Candidate picks and a completed stage do not prove delivery: a row can lack a usable name.
  // Use the recorded Plex diff, including retained titles, and stay neutral until it is available.
  const hasBuiltRows = [...(savedRun.data?.users ?? []), ...(savedRun.data?.shared_rows ?? [])].some(
    (result) => (result.diff?.added?.length ?? 0) + (result.diff?.kept?.length ?? 0) > 0,
  );

  // Nobody's own results mention a row that is the same for everyone.
  const troubled = (savedRun.data?.shared_rows ?? []).filter((row) => row.status === "error" || row.status === "skipped");

  const privacy = savedRun.data?.privacy;
  const flaggedNames = new Set(privacyWarnings(privacy).map((name) => name.toLowerCase()));
  const writeFailed = privacy?.write_failed ?? [];
  const unchecked = privacy?.unchecked ?? [];
  const privacyWarned = hasPrivacyWarning({ status: finishedStatus ?? "", privacy });
  // The run's own people come first, so names still show while the users list is loading or has failed.
  const nameOf = displayNameLookup([...(savedRun.data?.users ?? []), ...(usersQuery.data ?? [])]);

  // The finished run replaces the step's "First run" title in the shell's page header.
  const began = savedRun.data?.began_at;
  const ended = savedRun.data?.finished_at;
  const seconds = began && ended ? Math.max(1, Math.round((Date.parse(ended) - Date.parse(began)) / 1000)) : null;
  const builtFor = (savedRun.data?.users ?? []).filter((person) => person.status === "ok" || person.status === "cold_start").length;
  const anySkipped = (savedRun.data?.users ?? []).some((person) => person.status === "skipped");
  const builtLine =
    builtFor > 0 && seconds !== null
      ? `Built for ${people(builtFor)} in ${formatDuration(seconds * 1000, "words")}. `
      : "";
  const headerTitle = failed
    ? "The run needs attention"
    : stopped
      ? "The run stopped before it finished"
      : hasBuiltRows ? "Your rows are on Plex" : "First run complete";
  const headerWhy = failed
    ? "Check the per-person results before trying again. The Runs page keeps the full result and error details."
    : stopped
      ? "Some rows may not be on Home yet. Run again to finish them."
      : hasBuiltRows
        ? `${builtLine}${
            onlyTheOwner(usersQuery.data)
              ? "You see your rows on your Home screen next time you open Plex."
              : "Each person sees their rows on their Home screen next time they open Plex."
          } ${REFRESHES}.${anySkipped ? " Skipped people are listed in the results." : ""}`
        : "No built rows were recorded for the people in this run. Review their results and check the full run details after finishing setup.";
  const badgeVariant = finishedStatus === "ok" ? (privacyWarned ? "warning" : "success") : stopped ? "warning" : "destructive";
  const badgeText = finishedStatus === null ? "" : runHealth({ status: finishedStatus, privacy }).label;
  useEffect(() => {
    if (!finished) {
      setHeader?.(null);
      return;
    }
    setHeader?.({
      title: headerTitle,
      why: headerWhy,
      stepLabel: `Step ${TOTAL_STEPS} of ${TOTAL_STEPS}`,
      badge: { text: badgeText, variant: badgeVariant },
    });
    return () => setHeader?.(null);
  }, [finished, headerTitle, headerWhy, badgeText, badgeVariant, setHeader]);

  return (
    <div className="space-y-6">
      {started && savedRun.isError && <ErrorState error={savedRun.error} onRetry={() => void savedRun.refetch()} />}
      {!started && (
        <div className="space-y-6">
          {/* No time estimate: nothing recorded before a first run says how long this server takes,
              and a number guessed from the people count would be invented. */}
          <Card>
            <CardContent className="space-y-2 p-4">
              <p className="text-sm font-medium">
                {usersQuery.data === undefined
                  ? "Checking who gets a row…"
                  : willGetRow.length === 0
                    ? "No one is switched on yet"
                    : `${plural(willGetRow.length, "person gets", "people get")} a row`}
              </p>
              {willGetRow.length > 0 && (
                <details className="text-sm text-muted-foreground">
                  <summary className="cursor-pointer hover:text-foreground">Show names</summary>
                  <p className="mt-2">{willGetRow.map((user) => personName(user)).join(", ")}</p>
                </details>
              )}
              {willGetRow.length > 0 && (
                <p className="text-sm text-muted-foreground">
                  {REFRESHES}. You can change the time later, on the Rows page.
                </p>
              )}
              {usersQuery.data !== undefined && willGetRow.length === 0 && (
                <p className="text-sm text-muted-foreground">
                  Go back to step 5 and switch someone on, or skip this step. Anyone you switch on later gets rows too.{" "}
                  {REFRESHES}.
                </p>
              )}
            </CardContent>
          </Card>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
            <Button
              size="lg"
              onClick={() => run.mutate()}
              disabled={run.isPending || (usersQuery.data !== undefined && willGetRow.length === 0)}
            >
              {run.isPending ? (
                <Loader2 className="animate-spin" aria-hidden="true" />
              ) : (
                <Play aria-hidden="true" />
              )}
              Build my rows
            </Button>
            {/* Finishing without a run is fine — nothing needs the first run to have happened.
                The nightly schedule builds rows anyway, and "Build my rows" waits on the Runs page. */}
            <button
              type="button"
              className="text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline disabled:opacity-50"
              onClick={() => finish.mutate(undefined)}
              disabled={run.isPending || finish.isPending}
            >
              Skip for now
            </button>
          </div>
        </div>
      )}

      {run.isError && (
        <MutationAlert error={run.error} fallback="Couldn’t start the run. Check the server log, then try again." />
      )}

      {/* Above the results, which run to many screens on a big server. */}
      {finished && (
        <div role="status" className="space-y-4">
          {failed && finishedError && (
            <div className="space-y-1">
              <p className="text-sm text-muted-foreground">
                Run failed. Details to copy when reporting it:
              </p>
              <p className="rounded-md bg-destructive/10 px-3 py-2 font-mono text-xs text-destructive-text">
                {finishedError}
              </p>
            </div>
          )}
          {privacyWarned && savedRun.data && (
            <div data-testid="first-run-privacy" className="space-y-2">
              <RunPrivacyCallout
                run={savedRun.data}
                displayName={nameOf}
                onFix={() => finish.mutate("/privacy")}
              />
              {(writeFailed.length > 0 || unchecked.length > 0) && (
                <p className="rounded-lg border border-warning/40 bg-warning/10 px-3.5 py-3 text-sm">
                  {writeFailed.length > 0 && `Couldn’t save share filters for ${nameList(writeFailed.map(nameOf))}. `}
                  {unchecked.length > 0 && `Couldn’t check what ${nameList(unchecked.map(nameOf))} can see.`}
                </p>
              )}
            </div>
          )}
          {troubled.length > 0 && (
            <ul className="space-y-1 rounded-lg border border-warning/40 bg-warning/10 px-3.5 py-3 text-sm">
              {troubled.map((row) => (
                <li key={row.collection_slug} className="[overflow-wrap:anywhere]">
                  “{row.row_title || row.collection_slug}” {row.status === "error" ? "had a problem" : "wasn’t built"}.{" "}
                  {row.reason ?? (row.error && friendlyError(row.error, "shared"))}
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
            {/* The saved run id keeps the start block away, so this is the only way to try again here. */}
            {(failed || stopped) && (
              <Button variant="outline" onClick={() => run.mutate()} loading={run.isPending} disabled={finish.isPending}>
                {!run.isPending && <Play aria-hidden="true" />}
                Run again
              </Button>
            )}
            <Button onClick={() => finish.mutate(undefined)} disabled={finish.isPending}>
              {failed ? "Finish setup anyway" : "Go to dashboard"}
            </Button>
          </div>
          {!failed && <NextSteps onGo={(to) => finish.mutate(to)} disabled={finish.isPending} />}
        </div>
      )}

      {started && (
        <QueryBoundary
          query={usersQuery}
          skeleton={<Skeleton className="h-48 w-full" />}
        >
          {(users) => {
            const enabled = users.filter(getsRow);
            const allUsersDone =
              enabled.length > 0 &&
              enabled.every((user) => {
                const p = userProgress(user);
                return (
                  p &&
                  isTerminalStage(p.stage)
                );
              });
            const results = (
              <div className="space-y-3">
                {!finished && allUsersDone && (
                  <p
                    className="inline-flex items-center gap-2 text-sm text-muted-foreground"
                    role="status"
                  >
                    <Loader2
                      className="h-3.5 w-3.5 animate-spin"
                      aria-hidden="true"
                    />
                    Finishing up: hiding each row from other people, then adding it to the Home screen.
                  </p>
                )}
                {!finished && (
                  <div className="flex items-center gap-3">
                    {/* Nothing after this step needs the run to have finished — it keeps
                        going server-side, and the Runs page streams the same progress. */}
                    <Button variant="ghost" onClick={() => finish.mutate(undefined)} disabled={finish.isPending}>
                      <ArrowRight aria-hidden="true" />
                      Continue
                    </Button>
                    <span className="text-xs text-muted-foreground">
                      The run keeps going. Follow it on Runs.
                    </span>
                  </div>
                )}
                {enabled.length > 0 && (
                  <div className="divide-y rounded-xl border bg-card">
                    {enabled.map((user) => (
                      <ProgressCard
                        key={user.id}
                        user={user}
                        progress={userProgress(user)}
                        runFinished={finished}
                        picks={recordedPicks[user.slug] ?? []}
                        privacyFlagged={flaggedNames.has(user.username.toLowerCase())}
                      />
                    ))}
                  </div>
                )}
                {enabled.length === 0 && (
                  <p className="text-sm text-muted-foreground">
                    No one is switched on. Go back to step 5 and switch someone on.
                  </p>
                )}
              </div>
            );
            if (!finished) return results;
            // Folded once it went well: what to do next matters more than a list of who got what.
            return (
              <details open={failed || stopped} className="space-y-3">
                <summary className="flex cursor-pointer flex-wrap justify-between gap-2 text-sm font-medium">
                  <span>What each person got</span>
                  <span className="text-muted-foreground">{people(enabled.length)}</span>
                </summary>
                <div className="pt-3">{results}</div>
              </details>
            );
          }}
        </QueryBoundary>
      )}

      {finish.isError && (
        <MutationAlert error={finish.error} fallback="Couldn’t finish setup. Try again." />
      )}
    </div>
  );
}
