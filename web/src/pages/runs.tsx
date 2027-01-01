import { ChevronRight, Play, Trash2, X } from "lucide-react";
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { OverflowMenu } from "@/components/rows/overflow-menu";
import { PageHeader } from "@/components/page-header";
import { ReadableRowName } from "@/components/rows/readable-row-name";
import { RunRowsDialog } from "@/components/runs/run-rows-dialog";
import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { clickedControl } from "@/lib/click-target";
import { formatDate, formatDuration, plural, runElapsedMs, sharedRows, timeAgo, triggerLabel } from "@/lib/format";
import {
  RUNS_PAGE,
  queryKeys,
  useCancelRun,
  useClearRuns,
  useCollections,
  useDismissNotification,
  useLibraries,
  useNotifications,
  useRunsPaged,
  useRunsSummary,
  useSchedule,
  useStartRun,
} from "@/lib/queries";
import { nextRowRun } from "@/lib/dashboard-status";
import { fullRunInFlight } from "@/lib/runs/full-run";
import { privacyWarnings } from "@/lib/runs/run-privacy";
import { runHealth } from "@/lib/runs/run-status";
import { isStopping } from "@/lib/runs/run-stopping";
import { useSSE } from "@/lib/sse";
import { dayAndTime, midSentence } from "@/lib/when";
import type { Run, RunsSummary } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useLiveClock } from "@/lib/hooks/use-live-clock";

function RunsSkeleton() {
  return (
    <div className="space-y-2">
      {Array.from({ length: 6 }, (_, i) => (
        <Skeleton key={i} className="h-12 w-full" />
      ))}
    </div>
  );
}

/** When a run started, as relative time. A live run re-reads the clock on the same second-by-second
 *  tick as its duration — computed once at render, "8m ago" sat frozen next to a duration reading
 *  "10m 54s" until something else re-rendered the row (#67).
 *
 *  A queued run says "queued", because `started_at` is stamped at INSERT: for a run still waiting on
 *  the writer lock this column was reporting the moment it was asked for as the moment it began. The
 *  time is kept — it is the useful part — and only the claim about what it means is corrected. */
export function RunStarted({ run }: { run: Run }) {
  const now = useLiveClock(!run.finished_at);
  const when = timeAgo(run.started_at, now);
  return <>{run.status === "queued" ? `queued ${when}` : when}</>;
}

/**
 * How long a run took. A finished run shows its fixed duration; a live one ticks up each second.
 *
 * A QUEUED run shows neither, because it has not started. `runs.started_at` is stamped by the
 * column default at INSERT — the moment the run is queued, not the moment it begins — so treating
 * "no finish time" as "running" made a run that was still waiting for the writer lock tick a
 * duration up from the button press, under a tooltip reading "Running…" beside a badge reading
 * "queued". Same rule as `jobDuration`: a duration requires the work to have started.
 */
export function RunDuration({ run }: { run: Run }) {
  const queued = run.status === "queued";
  const running = !queued && !run.finished_at;
  const now = useLiveClock(running);

  if (queued) {
    return (
      <span
        className="tabular-nums text-muted-foreground"
        title="Waiting to start."
      >
        —
      </span>
    );
  }
  if (running) {
    // Tick from when it BEGAN. A run still waiting its turn has not begun, so it counts nothing.
    const started = Date.parse(run.began_at ?? "");
    const elapsed = Number.isNaN(started) ? null : Math.max(0, now - started);
    return (
      <span className="tabular-nums text-muted-foreground" title="Running…">
        {elapsed != null ? formatDuration(elapsed) : "—"}
      </span>
    );
  }
  // A run cancelled while still queued never executed, so it has no duration. Measuring it from
  // `started_at`, which is set when the row is CREATED, would make three runs queued together and
  // cancelled nine minutes later each claim nine minutes of work none of them had done.
  if (!run.began_at) {
    return (
      <span className="text-muted-foreground" title="This run never started">
        never ran
      </span>
    );
  }
  const ms = runElapsedMs(run.began_at, run.finished_at);
  return (
    <span className="tabular-nums" title="How long this run took">
      {ms != null ? formatDuration(ms) : "—"}
    </span>
  );
}

/** What the run came to, in words, only when it was not a plain success. */
function RunResult({ run }: { run: Run }) {
  const health = runHealth(run);
  const word =
    health.tone === "warn" ? (
      <span className="text-warning">{plural(health.warnings, "warning")}</span>
    ) : run.status === "ok" ? null : (
      <span className={health.tone === "error" ? "text-destructive-text" : "text-muted-foreground"}>{health.label}</span>
    );
  return (
    <>
      {word && <span className="text-[13px] font-medium">{word}</span>}
      {run.dry_run && (
        <span className="text-[13px] text-muted-foreground" title="Nothing was written to Plex.">
          Dry run
        </span>
      )}
    </>
  );
}

/** "47", or "46 of 47" when someone was not built, with failures named. */
function RunPeople({ run }: { run: Run }) {
  const ok = run.stats.users_ok ?? 0;
  const failed = run.stats.users_error ?? 0;
  const total = ok + failed + (run.stats.users_skipped ?? 0);
  const shared = run.stats.shared_error ?? 0;
  return (
    <>
      {total === 0 && !run.finished_at ? (
        "—"
      ) : (
        <>
          {ok === total ? ok.toLocaleString() : `${ok.toLocaleString()} of ${total.toLocaleString()}`}
          <span className="md:hidden"> {total === 1 ? "person" : "people"}</span>
        </>
      )}
      {failed > 0 && <span className="block text-[13px] text-destructive-text">{failed.toLocaleString()} failed</span>}
      {shared > 0 && <span className="block text-[13px] text-destructive-text">{sharedRows(shared)} failed</span>}
    </>
  );
}

/** A number column. On a phone the header is gone, so the word follows the number, and a zero is left out. */
function CountCell({ count, word, comma = false }: { count: number; word: string; comma?: boolean }) {
  return (
    <TableCell
      className={cn(
        phoneDetail,
        "text-muted-foreground tabular-nums md:text-right",
        comma && phoneComma,
        count === 0 && "hidden md:table-cell",
      )}
    >
      {count.toLocaleString()}
      {count > 0 && <span className="md:hidden"> {word}</span>}
    </TableCell>
  );
}

// A phone shows two lines: the run and its people, then a comma sentence of the rest.
const phoneDetail = "order-5 p-0 text-[13px] md:p-2 md:text-sm";
// After the item, so a line that wraps never starts with a comma.
const phoneComma = "mr-1 after:content-[','] md:mr-0 md:after:content-none";

function RunRow({ run }: { run: Run }) {
  const cancel = useCancelRun();
  const stopping = isStopping(run, cancel.isSuccess);
  const navigate = useNavigate();
  const added = run.stats.titles_added ?? 0;
  const removed = run.stats.titles_removed ?? 0;
  return (
    // The whole row opens the run; the "#N" link stays for keyboard and middle-click.
    <TableRow
      className="group relative flex cursor-pointer flex-wrap items-center px-4 py-2.5 before:order-3 before:basis-full before:content-[''] md:table-row md:p-0 md:before:hidden"
      onClick={(event) => {
        // A modified click on the link opens a new tab, and this tab has to stay where it is.
        const modified = event.ctrlKey || event.metaKey || event.shiftKey || event.altKey;
        if (modified || clickedControl(event)) return;
        void navigate(`/runs/${run.id}`);
      }}
    >
      <TableCell className="order-1 min-w-0 flex-1 p-0 md:p-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <Link
            to={`/runs/${run.id}`}
            // Padded out to a 24px-plus target; the negative margin keeps the row's layout as it was.
            className="-m-1.5 inline-block rounded-sm p-1.5 font-medium tabular-nums group-hover:underline"
          >
            #{run.id}
          </Link>
          <RunResult run={run} />
          {!run.finished_at && (
            <Button
              variant="destructive"
              size="sm"
              className="h-6 px-2 text-xs"
              loading={cancel.isPending}
              disabled={cancel.isPending || stopping}
              onClick={() => cancel.mutate(run.id)}
              title="Finishes the current person, then stops."
            >
              {!cancel.isPending && <X aria-hidden="true" />}
              {stopping ? "Stopping…" : "Stop run"}
            </Button>
          )}
        </div>
        {cancel.isError && (
          <MutationAlert className="mt-1" error={cancel.error} fallback="Couldn’t stop that run. Try again." />
        )}
      </TableCell>
      <TableCell
        className={cn("order-4 p-0 text-[13px] text-muted-foreground md:p-2 md:text-sm", phoneComma)}
        title={formatDate(run.started_at)}
      >
        <RunStarted run={run} />
      </TableCell>
      <TableCell className={cn(phoneDetail, phoneComma, "text-muted-foreground")}>{triggerLabel(run.trigger)}</TableCell>
      <TableCell className={cn(phoneDetail, "text-muted-foreground", added + removed > 0 && phoneComma)}>
        <RunDuration run={run} />
      </TableCell>
      <TableCell className="order-2 p-0 text-right tabular-nums md:p-2">
        <RunPeople run={run} />
      </TableCell>
      <CountCell count={added} word="added" comma={removed > 0} />
      <CountCell count={removed} word="removed" />
      <TableCell className="hidden w-8 text-right md:table-cell">
        <ChevronRight
          aria-hidden="true"
          className="ml-auto h-4 w-4 text-faint-foreground group-hover:text-foreground"
        />
      </TableCell>
    </TableRow>
  );
}

/** "Next run tomorrow at 03:30", for the line under the page's title. */
function NextRun() {
  const schedule = useSchedule();
  if (schedule.isPending) return null;
  if (schedule.isError) return <>Next run unknown</>;
  const next = nextRowRun(schedule.data);
  const when = next ? dayAndTime(next.at) : null;
  if (!when) return <>No run scheduled</>;
  return (
    <>
      Next run {midSentence(when.day)} at {when.time}
    </>
  );
}

/** "The run today at 04:00 failed.", or who failed in it when the rest finished. */
function failedRunText({ started_at, failed }: NonNullable<RunsSummary["unresolved"]>): string {
  const when = dayAndTime(started_at);
  const day = when && (/^(Today|Yesterday)$/.test(when.day) ? midSentence(when.day) : `on ${when.day}`);
  const run = when ? `the run ${day} at ${when.time}` : "a run";
  return failed ? `${failed} in ${run}.` : `${run.charAt(0).toUpperCase()}${run.slice(1)} failed.`;
}

/** The history's problems, which may sit further back than the runs loaded. Nothing when there are none. */
function RunProblems() {
  const summary = useRunsSummary();
  const notifications = useNotifications();
  const dismiss = useDismissNotification();
  if (summary.isError) {
    return (
      <MutationAlert
        className="mb-4"
        error={summary.error}
        fallback="Couldn’t check the run history for warnings and failures. Try again."
        onRetry={() => void summary.refetch()}
      />
    );
  }
  if (!summary.data) return null;
  const { warned, newest_warned: newest, unresolved } = summary.data;
  // Not before the dismissals are read, or a dismissed failure flashes. If they can't be, it shows.
  const failed =
    notifications.isPending || (unresolved && notifications.data?.dismissed.includes(unresolved.alert_id))
      ? null
      : unresolved;
  if (warned === 0 && !failed) return null;
  return (
    <div role="status" className="mb-4 rounded-xl border border-warning/30 bg-warning/10 px-4 py-2.5 text-sm">
      {failed && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p>
            {failedRunText(failed)}{" "}
            <Link to={`/runs/${failed.id}`} className="underline underline-offset-2 hover:text-foreground">
              Open run #{failed.id}
            </Link>
          </p>
          <Button
            variant="outline"
            size="sm"
            loading={dismiss.isPending}
            onClick={() => dismiss.mutate(failed.alert_id)}
          >
            Dismiss
          </Button>
        </div>
      )}
      {warned > 0 && (
        <p>
          {plural(warned, "run has", "runs have")} warnings.
          {newest && (
            <>
              {" "}
              Newest: {privacyWarnings(newest.privacy).join(", ")}.{" "}
              <Link to={`/runs/${newest.id}`} className="underline underline-offset-2 hover:text-foreground">
                Open run #{newest.id}
              </Link>
            </>
          )}
        </p>
      )}
    </div>
  );
}

export function RunsPage() {
  // A row links here as /runs?row=<slug> to show only the runs that built it.
  const queryClient = useQueryClient();
  const [params] = useSearchParams();
  const rowSlug = params.get("row") ?? undefined;
  const runsQuery = useRunsPaged(rowSlug);
  // A page is a page of the SAME list; flattening here keeps every consumer below unaware that
  // the history is fetched in chunks.
  const runs = (runsQuery.data?.pages ?? []).flat();
  const summary = useRunsSummary();
  const collections = useCollections();
  const inFlight = fullRunInFlight(runs, collections.data);
  const startRun = useStartRun();
  // Live updates. Without this the list is a snapshot: a run that finishes leaves its row reading
  // "Running" with a ticking timer for as long as the page stays open, because nothing refetches. That
  // makes a cancel that HAS worked look like one that was ignored: the operator watches this page,
  // and this page never changes its mind.
  // A run that starts while only finished ones are listed is announced by `run.progress` alone:
  // nothing is polling until it is in the list.
  const refetchRuns = () => void queryClient.invalidateQueries({ queryKey: queryKeys.runs });
  useSSE({ onRunProgress: refetchRuns, onRunFinished: refetchRuns, onReconnect: refetchRuns });
  const clearRuns = useClearRuns();
  const [clearOpen, setClearOpen] = useState(false);
  const libraries = useLibraries();
  const row = rowSlug ? collections.data?.find((c) => c.slug === rowSlug) : undefined;

  return (
    <div>
      <PageHeader
        title="Runs"
        // All rows' next run, so it says nothing while the list is one row's.
        subtitle={rowSlug ? undefined : <NextRun />}
        actions={
          <>
            <RunRowsDialog
              onRun={(collection_ids, dry_run) => startRun.mutate({ collection_ids, dry_run })}
              isPending={startRun.isPending}
            />
            {inFlight ? (
              <Button asChild>
                <Link to={`/runs/${inFlight.id}`}>See the run</Link>
              </Button>
            ) : (
              <Button
                onClick={() => startRun.mutate({})}
                loading={startRun.isPending}
              >
                {!startRun.isPending && <Play aria-hidden="true" />}
                Run all rows now
              </Button>
            )}
            {!rowSlug && (summary.data?.total ?? 0) > 0 && (
              <OverflowMenu
                label="More run actions"
                variant="outline"
                items={[
                  {
                    label: "Clear run history",
                    icon: Trash2,
                    danger: true,
                    onSelect: () => setClearOpen(true),
                  },
                ]}
              />
            )}
          </>
        }
      />

      {/* Not while filtered to one row: these count every run. */}
      {!rowSlug && <RunProblems />}

      <Dialog open={clearOpen} onOpenChange={setClearOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Clear all run history?</DialogTitle>
            <DialogDescription>
              Permanently deletes the run list and step-by-step logs. Your Plex rows, saved picks and watched-pick counts are kept.
            </DialogDescription>
          </DialogHeader>
          {clearRuns.isError && (
            <MutationAlert
              error={clearRuns.error}
              fallback="Couldn’t clear the runs. Try again."
            />
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setClearOpen(false)}>
              Keep run history
            </Button>
            <Button
              variant="destructive"
              loading={clearRuns.isPending}
              onClick={() =>
                clearRuns.mutate(undefined, {
                  onSuccess: () => setClearOpen(false),
                })
              }
            >
              {!clearRuns.isPending && <Trash2 aria-hidden="true" />}
              Clear run history
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* A refused or failed run says why in plain English (e.g. PMS too old, Plex unreachable).
          Swallowing that left the button looking like it had done nothing at all. */}
      {startRun.isError && (
        <MutationAlert
          className="mb-4"
          error={startRun.error}
          fallback="Couldn’t start that run. Check the server log, then try again."
        />
      )}

      {/* Filtered to one row (linked from the Rows page) — say so, and offer a way back to all runs. */}
      {rowSlug && (
        <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">Showing runs that built</span>
          {row ? <ReadableRowName row={row} libraries={libraries.data ?? []} /> : <span className="font-medium">{rowSlug}</span>}
          <Button asChild variant="ghost" size="sm">
            <Link to="/runs">
              <X aria-hidden="true" />
              Show all runs
            </Link>
          </Button>
        </div>
      )}

      <QueryBoundary
        query={runsQuery}
        skeleton={<RunsSkeleton />}
        isEmpty={() => runs.length === 0}
        empty={
          <EmptyState
            title={rowSlug ? "No runs for this row yet" : "No run history"}
            // Not "it runs on its schedule": a row with a blank one never runs on a timer.
            hint="Start one above."
          />
        }
      >
        {() => (
          <div className="space-y-3">
            <div className="overflow-hidden rounded-xl border bg-card">
              <Table>
                <TableHeader className="hidden md:table-header-group">
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Run</TableHead>
                    <TableHead>Started</TableHead>
                    <TableHead>Trigger</TableHead>
                    <TableHead>Took</TableHead>
                    <TableHead className="text-right">People</TableHead>
                    <TableHead className="text-right">Added</TableHead>
                    <TableHead className="text-right">Removed</TableHead>
                    <TableHead className="w-8">
                      <span className="sr-only">Open</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody className="block md:table-row-group">
                  {runs.map((run) => (
                    <RunRow key={run.id} run={run} />
                  ))}
                </TableBody>
              </Table>
            </div>
            {/* Explicit, not infinite scroll: this is an ops list people read to find one run, and
                a page that grows as you scroll makes "the oldest one" unreachable. */}
            {runsQuery.hasNextPage && (
              <div className="flex justify-center">
                <Button
                  variant="outline"
                  onClick={() => void runsQuery.fetchNextPage()}
                  loading={runsQuery.isFetchingNextPage}
                >
                  Load {RUNS_PAGE} more
                </Button>
              </div>
            )}
          </div>
        )}
      </QueryBoundary>
    </div>
  );
}
