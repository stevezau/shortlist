import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Play } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";

import {
  QueryBoundary,
  EmptyState,
  ErrorState,
} from "@/components/query-boundary";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { RunLogPanel } from "@/components/runs/run-log-panel";
import { RunPhaseTimeline } from "@/components/runs/run-phase-timeline";
import { RunPrivacyCallout } from "@/components/runs/run-privacy-callout";
import { RunSlowPlexCallout } from "@/components/runs/run-slow-plex-callout";
import { RunStatTiles } from "@/components/runs/run-stat-tiles";
import { RunPeopleTab } from "@/components/runs/run-people-tab";
import { RunRowsTab } from "@/components/runs/run-rows-tab";
import { CommonFailure, RunFailureBanner } from "@/components/runs/run-failures";
import { Tabs, TabPanel } from "@/components/ui/tabs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, apiUrl } from "@/lib/api";
import { themedName } from "@/lib/rows/collections";
import {
  formatDate,
  timeAgo,
  triggerLabel,
} from "@/lib/format";
import {
  queryKeys,
  useCancelRun,
  useCollections,
  useRun,
  useStartRun,
  useUsers,
  useSettings,
} from "@/lib/queries";
import { mergeRunLog, stageBelongsToRun } from "@/lib/runs/run-log";
import { groupRunByRow } from "@/lib/runs/run-rows";
import { isTerminalStage } from "@/lib/runs/run-stages";
import { privacyFindings } from "@/lib/runs/run-privacy";
import { isStopping } from "@/lib/runs/run-stopping";
import { RunProgress } from "@/components/runs/run-progress";
import { useSSE } from "@/lib/sse";
import type { RunDetail, RunLogEntry, RunUserStageEvent } from "@/lib/types";
import { displayNameLookup, personName } from "@/lib/people/user-names";

type RunTab = "people" | "rows" | "log";

export function RunDetailPage() {
  const { id } = useParams();
  const runId = Number(id);
  if (!Number.isFinite(runId)) {
    return (
      <EmptyState
        title="That run doesn’t exist"
        hint="The link may be wrong, or the run was removed."
        action={
          <Button asChild variant="outline">
            <Link to="/runs">Back to all runs</Link>
          </Button>
        }
      />
    );
  }
  // Keyed, because "Run all rows now" moves to another run on the same route: the log, the Stop and Run
  // again results and the log filters all belong to one run and must go with it.
  return <RunDetailView key={runId} runId={runId} />;
}

function RunDetailView({ runId }: { runId: number }) {
  const runQuery = useRun(runId, true);
  const usersQuery = useUsers();
  const queryClient = useQueryClient();
  const cancel = useCancelRun();
  const startRun = useStartRun();
  const navigate = useNavigate();
  // Built from the run's own people first, so names still show while the users list is loading or
  // has failed; the list adds the accounts this run built nothing for.
  const displayName = displayNameLookup([...(runQuery.data?.users ?? []), ...(usersQuery.data ?? [])]);
  // Run results carry slug/username but no user id, so map slug → id to deep-link each result to
  // its user page. Users removed from Plex since the run won't be in the map — those stay plain text.
  const idBySlug = new Map(
    (usersQuery.data ?? []).map((user) => [user.slug, user.id]),
  );
  // Row slug → current name, for rows this run delivered no title for. A run where every person was
  // skipped has no `row_title` anywhere in its results, so without this the tree would show slugs.
  const collectionsQuery = useCollections();
  const rowTitles = Object.fromEntries(
    (collectionsQuery.data ?? []).map((row) => [row.slug, themedName(row, row.name)]),
  );

  // What "Run again" sends: the run's own request, unless a row or person it named has since gone. A list
  // still loading cannot say, so the button waits; one that failed to load leaves the request as recorded.
  const requested = runQuery.data?.stats.requested;
  const gone = (ids: number[] | null, known: { id: number }[] | undefined) =>
    known !== undefined && (ids ?? []).some((id) => !known.some((item) => item.id === id));
  const replayGone =
    requested !== undefined &&
    (gone(requested.user_ids, usersQuery.data) || gone(requested.collection_ids, collectionsQuery.data));
  const replay = replayGone ? undefined : requested;
  const replayKnown =
    !(requested?.user_ids && usersQuery.isPending) && !(requested?.collection_ids && collectionsQuery.isPending);

  // The activity log: seed from the server's in-memory buffer, then top it up live from the SSE
  // stage stream. Held in a ref+state so appends don't depend on stale closures.
  const logQuery = useQuery({
    queryKey: queryKeys.runLog(runId),
    queryFn: () => api.getRunLog(runId),
  });
  const [liveLog, setLiveLog] = useState<RunLogEntry[]>([]);
  // Seed from the server snapshot; mergeRunLog dedups, so re-merging the same data is a no-op and an
  // event captured by BOTH the snapshot and the live stream is never doubled.
  // Effect is the right tool here and the rule is suppressed deliberately: this state is a merge of
  // two external sources (the fetched snapshot and the live SSE stream), so it cannot be derived
  // from props — there is nothing to derive it FROM until the query resolves.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (logQuery.data) {
      setLiveLog((prev) => mergeRunLog(prev, logQuery.data, runId));
    }
  }, [logQuery.data, runId]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const appendStage = useCallback(
    (event: RunUserStageEvent) => {
      setLiveLog((prev) => mergeRunLog(prev, [event], runId));
    },
    [runId],
  );

  // Keep an in-flight run's page live: refetch when someone finishes, and append every stage to
  // the activity log so it scrolls in real time. Guarded on run_id — appendStage/mergeRunLog already
  // drop events for another run from the LOG, and so is the refetch, or sitting on
  // finished run #12 while run #40 streamed would refetch #12 on every one of #40's events.
  useSSE({
    onReconnect: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.run(runId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.runs });
      void queryClient.invalidateQueries({ queryKey: queryKeys.runLog(runId) });
    },
    onRunUserStage: (event) => {
      appendStage(event);
      // Someone's result lands with their last stage. The steps before it are in the log line above, and reading a
      // big run again for each of them would never stop.
      const queued = runQuery.data?.status === "queued";
      if (stageBelongsToRun(event, runId) && (queued || isTerminalStage(event.stage))) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.run(runId) });
      }
    },
    onRunFinished: (event) => {
      if (event.run_id === runId) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.run(runId) });
        void queryClient.invalidateQueries({ queryKey: queryKeys.runs });
        // The run's logged warnings and errors reach the log through this read only — the stage
        // stream above carries narration. `mergeRunLog` dedupes by seq, so re-reading is safe.
        void queryClient.invalidateQueries({ queryKey: queryKeys.runLog(runId) });
      }
    },
  });

  // A failed log fetch with nothing to show is otherwise indistinguishable from "no log was ever
  // recorded" — RunLogPanel's own empty state says the latter, which is a lie when the former is
  // true. Live SSE stage events can still fill `liveLog` even if the initial snapshot failed, so
  // this only takes over when there is truly nothing to show.
  const logFailed = logQuery.isError && liveLog.length === 0;
  // Who this run found could see rows that are not theirs, by slug: both tabs mark them "not private". Empty for a
  // run that did not measure, because unmeasured is not flagged. Plex ignores letter case in a username.
  const findings = new Set(privacyFindings(runQuery.data?.privacy).map((name) => name.toLowerCase()));
  const notPrivate = new Set(
    runQuery.data?.users.filter((user) => findings.has(user.username.toLowerCase())).map((user) => user.slug),
  );

  return (
    <div className="space-y-6">
      <QueryBoundary
        query={runQuery}
        skeleton={<Skeleton className="h-64 w-full" />}
      >
        {(run) => (
          <div className="space-y-6">
            <PageHeader
              className="mb-0"
              title={
                // The breadcrumb is part of the title line, so this page's title sits at the same
                // height as every other page's.
                <>
                  <Link to="/runs" className="font-normal text-muted-foreground hover:text-foreground">
                    Runs
                  </Link>
                  <span className="font-normal text-faint-foreground">{" / "}</span>
                  Run #{run.id}
                </>
              }
              // `runs.started_at` is stamped at INSERT — when the run was ASKED for, not when it
              // began — so a run still waiting on the writer lock read "started 03:30 · still
              // running" directly under a badge saying "Queued". This is also the page the Rows
              // page's Run button lands on, which made it the first thing you saw after pressing
              // it. Same rule as RunDuration: don't claim it started until it has.
              subtitle={
                run.status === "queued" ? (
                  <>
                    {triggerLabel(run.trigger)}, queued {formatDate(run.started_at)}, waiting to start
                  </>
                ) : !run.began_at ? (
                  // Cancelled or reaped while still queued. Its status is no longer "queued", so
                  // without this branch it would claim "started 03:30 · finished 03:39" — the same
                  // nine minutes the list row calls "never ran", directly above a Duration cell
                  // reading "—".
                  <>
                    {triggerLabel(run.trigger)}, queued {formatDate(run.started_at)}, never started
                  </>
                ) : (
                  // Absolute AND relative: "finished 3 Oct, 02:39" answers which night, "2m ago"
                  // answers whether this is the run you just started. The start time is in the
                  // summary's Duration cell.
                  <>
                    {triggerLabel(run.trigger)},{" "}
                    {run.finished_at ? (
                      <>
                        finished {formatDate(run.finished_at)}{" "}
                        <span className="whitespace-nowrap">({timeAgo(run.finished_at)})</span>
                      </>
                    ) : (
                      `started ${formatDate(run.began_at)}`
                    )}
                  </>
                )
              }
              actions={
                <>
                  {run.dry_run && (
                    <Badge variant="outline">
                      Dry run. Nothing was written to Plex.
                    </Badge>
                  )}
                  {/* The same file the Log tab's Download gives, without opening the tab first. */}
                  <Button asChild variant="outline">
                    <a href={apiUrl(`/api/runs/${run.id}/log?format=text`)} download>
                      <Download aria-hidden="true" />
                      Download log
                    </a>
                  </Button>
                  {!run.finished_at && (
                    <Button
                      variant="outline"
                      loading={cancel.isPending}
                      disabled={cancel.isPending || isStopping(run, cancel.isSuccess)}
                      onClick={() => cancel.mutate(run.id)}
                      title="Finishes the current person, then stops. Everyone already done stays."
                    >
                      {isStopping(run, cancel.isSuccess) ? "Stopping…" : "Stop run"}
                    </Button>
                  )}
                  {/* Outline, not amber: a past run is a record. "Run again" sends back exactly what this run was
                      asked for; without that, the button says it runs everything. */}
                  {run.finished_at && (
                    <Button
                      variant="outline"
                      loading={startRun.isPending}
                      disabled={!replayKnown}
                      title={
                        run.stats.requested
                          ? undefined
                          : "This run didn’t record what it covered, so this runs every row for everyone."
                      }
                      onClick={() =>
                        startRun.mutate(replay ?? {}, {
                          onSuccess: (created) => void navigate(`/runs/${created.run_id}`),
                        })
                      }
                    >
                      {!startRun.isPending && <Play aria-hidden="true" />}
                      {!replay ? "Run all rows now" : replay.dry_run ? "Run again (dry run)" : "Run again"}
                    </Button>
                  )}
                </>
              }
            />

            {run.finished_at && replayGone && (
              <p className="text-sm text-muted-foreground">
                A row or person this run covered no longer exists, so it can’t be run again as it was.
              </p>
            )}

            {/* A refused start says why in plain English (PMS too old, Plex unreachable). */}
            {startRun.isError && (
              <MutationAlert
                error={startRun.error}
                fallback="Couldn’t start that run. Check the server log, then try again."
              />
            )}

            {cancel.isError && (
              <MutationAlert error={cancel.error} fallback="Couldn’t stop that run. Try again." />
            )}

            <RunProgress run={run} entries={liveLog} />

            <RunFailureBanner run={run} />

            {/* The summary is the answer to "how did this run go", so it sits above the tabs and
                stays on every tab: the tabs are views of the detail, not of the result.
                Stats are only final once a run ends; while it is live the progress above says why
                it is taking the time it is. */}
            {run.finished_at && (
              <RunStatTiles
                run={run}
                displayName={displayName}
                owner={usersQuery.data?.find((user) => user.user_type === "owner")?.username}
              />
            )}
            {run.finished_at && <RunPrivacyCallout run={run} displayName={displayName} />}
            {run.finished_at && (
              <RunSlowPlexCallout found={run.stats.slow_smart_collections} />
            )}

            <CommonFailure run={run} />

            <RunSections
              run={run}
              rowTitles={rowTitles}
              idBySlug={idBySlug}
              liveLog={liveLog}
              notPrivate={notPrivate}
              logError={logFailed ? logQuery.error : null}
              onRetryLog={() => void logQuery.refetch()}
            />
          </div>
        )}
      </QueryBoundary>
    </div>
  );
}

/** The People, Rows and Log tabs. The metrics and the failure banner are not tabbed: they are the answer to "how did
 *  this run go", whichever detail you came for. */
function RunSections({
  run,
  rowTitles,
  idBySlug,
  liveLog,
  notPrivate,
  logError,
  onRetryLog,
}: {
  run: RunDetail;
  rowTitles: Record<string, string>;
  idBySlug: ReadonlyMap<string, number>;
  liveLog: RunLogEntry[];
  notPrivate: ReadonlySet<string>;
  /** Set when the log couldn't be read and there is nothing to show in its place. */
  logError: unknown;
  onRetryLog: () => void;
}) {
  const paused = useSettings().data?.["paused_all"] === true;
  const [params, setParams] = useSearchParams();
  const { state } = useLocation() as { state: unknown };
  const view = groupRunByRow(run, rowTitles);
  // Where the page opens, decided once: a run that ends while you watch someone must not switch tabs under you.
  // A run in flight is watched by person, and a run of one person is about them.
  const [opensOn] = useState<RunTab>(() =>
    !run.finished_at || run.users.length === 1 || (view.groups.length === 0 && run.users.length > 0) ? "people" : "rows",
  );
  // One row at a time, so the list of rows stays in view. A run of one row opens on it.
  const [openRow, setOpenRow] = useState<string | null>();
  const open = openRow === undefined ? (view.groups.length === 1 ? (view.groups[0]?.slug ?? null) : null) : openRow;
  const asked = params.get("tab");
  const linkedPerson = run.users.some((user) => user.slug === params.get("user"));
  const wanted: RunTab =
    asked === "people" || asked === "rows" || asked === "log" ? asked : linkedPerson ? "people" : opensOn;
  // A run asked only for shared rows has nobody in it, and neither does one still finding out who is.
  const hasPeople = run.users.length > 0;
  const tab = wanted === "people" && !hasPeople ? "rows" : wanted;
  const setTab = (next: RunTab) => {
    const search = new URLSearchParams(params);
    search.set("tab", next);
    // The state says how you reached the person who is open, which a look at the log does not change.
    setParams(search, { replace: true, state });
  };

  return (
    <div className="space-y-4">
      <Tabs
        id="run-detail"
        value={tab}
        onChange={setTab}
        ariaLabel="Run detail sections"
        options={[
          ...(hasPeople ? [{ value: "people" as const, label: "People" }] : []),
          { value: "rows", label: "Rows" },
          { value: "log", label: "Log" },
        ]}
      />
      <TabPanel id="run-detail" value={tab}>
        {tab === "people" ? (
          <RunPeopleTab run={run} groups={view.groups} idBySlug={idBySlug} liveLog={liveLog} notPrivate={notPrivate} />
        ) : tab === "rows" ? (
          <RunRowsTab run={run} view={view} open={open} onOpen={setOpenRow} notPrivate={notPrivate} paused={paused} />
        ) : logError ? (
          <ErrorState error={logError} onRetry={onRetryLog} />
        ) : (
          <div className="space-y-4">
            {run.finished_at && <RunPhaseTimeline entries={liveLog} />}
            <RunLogPanel
              runId={run.id}
              entries={liveLog}
              running={!run.finished_at}
              people={[...new Set(run.users.map((user) => user.slug))]}
              names={new Map(run.users.map((user) => [user.slug, personName(user)]))}
            />
          </div>
        )}
      </TabPanel>
    </div>
  );
}
