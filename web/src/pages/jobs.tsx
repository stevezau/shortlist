import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { type ComponentProps, useState } from "react";
import { useSearchParams } from "react-router";

import { CronPicker } from "@/components/fields/cron-picker";
import { ActivityFeed } from "@/components/jobs/activity-feed";
import { FailedJobsAlert } from "@/components/jobs/failed-jobs-alert";
import { BackupPanel } from "@/components/jobs/backup-panel";
import {
  BackupLive,
  DeleteOrphansDialog,
  DriftLive,
  PrivacySyncLive,
  PruneLive,
  SyncUsersLive,
  SyncWatchedLive,
} from "@/components/jobs/job-live";
import { JobRow } from "@/components/jobs/job-row";
import { MutationAlert } from "@/components/mutation-alert";
import { SaveStatus } from "@/components/save-status";
import { NightlyRunCard } from "@/components/jobs/nightly-run-card";
import { RowSchedules } from "@/components/jobs/row-schedules";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { driftFindings } from "@/lib/jobs/job-drift";
import { queuedReason, useRunActive, useWritesPlex } from "@/lib/jobs/job-activity";
import {
  queryKeys,
  useBuiltInScheduleLabel,
  useSchedule,
  useSettings,
  useSaveSettings,
} from "@/lib/queries";
import { useSSE } from "@/lib/sse";
import type {
  JobCatalogEntry,
  SyncFinishedEvent,
  SyncProgressEvent,
} from "@/lib/types";

/** Names for rows that render before the catalogue arrives, so a row is never blank-titled. The
 *  server's catalogue is authoritative and replaces these the moment it lands. */
const PENDING_LABELS: Record<string, string> = {
  "sync.history": "Sync watch history",
  "sync.users": "Sync people from Plex",
  "sync.check": "Check and fix rows on Plex",
  "privacy.sync": "Privacy sync",
  "backup.take": "Back up the database",
  "maintenance.prune": "Clear out old records",
  "themes.rotate": "Pick new row themes",
  "rows.suggest": "Suggest changes to rows",
  "watchlists.read": "Read Plex Watchlists",
  "email.send": "Send the missing titles email",
  "rows.visibility": "Show and hide rows for today",
  "library.index": "Index your libraries",
};

function pendingEntry(kind: string): JobCatalogEntry {
  return {
    kind,
    label: PENDING_LABELS[kind] ?? kind,
    description: "",
    manual: true,
    schedule_optional: false,
    schedule_setting: "",
    trigger: "",
    scheduled: false,
    next_run: null,
    last: null,
    total: 0,
    queued: 0,
    running: 0,
    failed: 0,
    failed_alert_id: null,
  };
}

// --- panels: settings and reference, revealed when a row is expanded -----------------------------

/**
 * The frequency editor, for any job that owns a cron.
 *
 * Generic on purpose: anything with a `schedule_setting` gets this, so no job can show when it
 * next runs without letting you change it.
 */
function SchedulePanel({ entry }: { entry: JobCatalogEntry }) {
  const queryClient = useQueryClient();
  const settings = useSettings();
  const schedule = useSchedule();
  const saveSettings = useSaveSettings();
  // Blank means the built-in default below, not off, so the blank preset itself says what it runs at.
  const blankLabel = useBuiltInScheduleLabel(entry.kind);
  if (!entry.schedule_setting) return null;

  // `null` is not "blank": it deletes the stored cron, which is the only way to say "use the
  // built-in default" for a schedule where a stored blank means OFF (server: scheduler._OFF_ABLE).
  const save = (cron: string | null) =>
    saveSettings.mutate(
      { [entry.schedule_setting]: cron },
      {
        onSuccess: () => {
          // Both, and both matter: the panel reads the EFFECTIVE cron from /api/schedule, and the
          // row's next-run comes from the catalogue. Without these a schedule you just changed goes
          // on showing the old one until the catalogue's idle poll comes round.
          queryClient.invalidateQueries({ queryKey: queryKeys.schedule });
          queryClient.invalidateQueries({ queryKey: queryKeys.jobsCatalog });
        },
      },
    );

  // A schedule that can be switched OFF has to be edited against the cron it ACTUALLY runs on, not
  // the stored setting: for those, a stored blank means off while an absent row means "the built-in
  // default", and `GET /api/settings` folds the default in, so the two are the same "" there. Reading
  // that made the off switch appear only once some other frequency had been saved — on a default
  // install there was no off control at all, for the one job the code goes out of its way to let you
  // switch off (scheduler._SETTINGS_JOBS).
  const source = entry.schedule_optional ? schedule : settings;
  // Until the saved value has arrived there is nothing to show: an empty picker reads as a saved
  // choice. A failed fetch is not a slow one, so it gets its own message and a way back.
  if (!source.data) {
    if (!source.isError) return <Skeleton className="h-8 w-72 max-w-full" />;
    return (
      <p role="alert" className="text-sm text-destructive-text">
        Couldn&rsquo;t load this schedule, so it can&rsquo;t be changed here
        right now.{" "}
        <button
          type="button"
          onClick={() => source.refetch()}
          className="underline underline-offset-4"
        >
          Try again
        </button>
      </p>
    );
  }

  const job = schedule.data?.jobs.find((j) => j.kind === entry.kind);
  const stored =
    (settings.data?.[entry.schedule_setting] as string | undefined) ?? "";

  return (
    <div className="space-y-2">
      {entry.schedule_optional ? (
        <>
          <CronPicker
            value={job?.cron ?? ""}
            onChange={save}
            blankLabel="Off"
            // The way back from Off. The cron comes from the server so the SPA never holds a second
            // copy of it, and picking it saves `null` rather than a cron, so the setting goes back to
            // inheriting the built-in time instead of pinning today's value of it.
            defaultCron={job?.default_cron ?? ""}
            onRestoreDefault={() => save(null)}
          />
          <p className="text-xs text-muted-foreground">
            Off means it never runs on its own. The button on this row still works.
          </p>
        </>
      ) : (
        <CronPicker value={stored} onChange={save} blankLabel={blankLabel} />
      )}
      <SaveStatus
        isPending={saveSettings.isPending}
        isError={saveSettings.isError}
        error={saveSettings.error}
        saved={saveSettings.isSuccess}
        onRetry={() => {
          const cron = saveSettings.variables?.[entry.schedule_setting];
          if (cron !== undefined) save(cron as string | null);
        }}
      />
    </div>
  );
}

type RowProps = Omit<ComponentProps<typeof JobRow>, "action" | "live">;

/**
 * A job whose button only queues it: the row polls for the outcome, so a slow job (a Plex write, an AI
 * call) can't end in a proxy timeout that reads as a failure. The default for any manual job with
 * nothing of its own to show.
 */
function QueuedJobRow(row: RowProps) {
  const queryClient = useQueryClient();
  const run = useMutation({
    mutationFn: () => api.runJob(row.entry.kind, {}, true),
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.jobs }),
  });
  return (
    <JobRow
      {...row}
      action={{ label: "Run", run: () => run.mutate(), pending: run.isPending }}
      // Named for its first user; it shows any queued job's failure to start.
      live={run.isError ? <PrivacySyncLive privacySync={run} /> : null}
    />
  );
}

/**
 * The job catalogue: every kind, its health, and its next run.
 *
 * Fast while something is in flight, SLOW when idle — never `false`. Stopping altogether meant a job
 * queued anywhere else (the scheduler firing, another tab, a row edit) never showed up here: the page
 * that exists to show background work was the one place that didn't know it had started, while the
 * header's activity icon — which always polls — did.
 */
function useJobCatalog() {
  return useQuery({
    queryKey: queryKeys.jobsCatalog,
    queryFn: api.getJobCatalog,
    refetchInterval: (query) =>
      (query.state.data ?? []).some((e) => e.running + e.queued > 0)
        ? 3_000
        : 15_000,
  });
}

/**
 * The Job history tab of the Activity page: every job run across every kind, newest first.
 *
 * It was the "Activity" half of a "Jobs | Activity" switch inside the Jobs tab — a second row of tabs
 * under the page's own. Its own tab answers the same question ("what has my server been doing?") with
 * one level of navigation, and the Jobs tab's "See what failed" lands here filtered to failures
 * (`?tab=history&filter=failed`).
 */
export function JobHistoryPanel() {
  const [searchParams] = useSearchParams();
  const catalog = useJobCatalog();
  return (
    <div className="space-y-3">
      {catalog.isError && (
        <MutationAlert
          error={catalog.error}
          fallback="Couldn't load job names. Try again."
          onRetry={() => catalog.refetch()}
        />
      )}
      <FailedJobsAlert catalog={catalog.data ?? []} />
      <ActivityFeed
        catalog={catalog.data ?? []}
        initialFilter={searchParams.get("filter") === "failed" ? "failed" : "all"}
      />
    </div>
  );
}

/**
 * The Jobs tab of the Activity page (it was the Jobs page until the two merged): every piece of
 * background maintenance Shortlist does, as a compact list: name, last run, next run, and the button.
 * A job is a LINE, and its description, settings and history open on demand.
 *
 * The previous design gave each job a full card with its paragraph and its controls permanently on
 * screen: nine of those was ~1800px of scrolling, four of them jobs you can never start, and no
 * cross-job feed at all. That feed is the Job history tab now.
 */
export function JobsPanel() {
  const queryClient = useQueryClient();
  const [, setSearchParams] = useSearchParams();
  // `?tab=` belongs to the Activity page this panel sits in; the badges below move it to the history.
  const showHistory = (filter?: "failed") =>
    setSearchParams(filter ? { tab: "history", filter } : { tab: "history" }, { replace: true });

  const catalog = useJobCatalog();

  // One EventSource for the whole page (rules/frontend.md); the two sync jobs read the slice of
  // `sync.*` events carrying their own `kind`. `null` = idle, so no bar shows until a run starts.
  // `heardAt` is when the last progress event arrived, to tell a newer catalogue answer from an older one.
  const [watchedProgress, setWatchedProgress] = useState<
    (SyncProgressEvent & { heardAt: number }) | null
  >(null);
  const [usersProgress, setUsersProgress] = useState<SyncProgressEvent | null>(
    null,
  );
  // The watched sync's POST returns the moment it's queued (202 "started"), so its OUTCOME only
  // arrives on the bus. The users sync's POST awaits the whole thing, so its mutation result is
  // authoritative — the bus just drives its live bar.
  const [watchedResult, setWatchedResult] = useState<SyncFinishedEvent | null>(
    null,
  );
  // The run ended without this page hearing how, so the row's last outcome is what there is to read.
  const [finishMissed, setFinishMissed] = useState(false);
  // Gate on the one irreversible half of "Fix N rows" — see the button's own comment.
  const [confirmDelete, setConfirmDelete] = useState(false);

  useSSE({
    onReconnect: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.jobsCatalog });
      void queryClient.invalidateQueries({ queryKey: queryKeys.jobs });
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
    },
    onSyncProgress: (event) => {
      if (event.kind === "watched") {
        // A run has just appeared. Ask the catalogue again, dropping any request already on its way:
        // one sent before the job started would report it idle and take the bar down.
        if (watchedProgress === null) {
          void queryClient.invalidateQueries({ queryKey: queryKeys.jobsCatalog });
        }
        setWatchedProgress({ ...event, heardAt: Date.now() });
        setFinishMissed(false);
        setWatchedResult(null); // a fresh run supersedes the last result line
      } else if (event.kind === "users") {
        setUsersProgress(event);
      }
    },
    onSyncFinished: (event) => {
      if (event.kind === "watched") {
        setWatchedProgress(null);
        setWatchedResult(event);
        // The watched sync refreshes each user's picks-watched — repaint the users list once done.
        queryClient.invalidateQueries({ queryKey: queryKeys.users });
        queryClient.invalidateQueries({ queryKey: queryKeys.jobs });
      } else if (event.kind === "users") {
        setUsersProgress(null);
      }
      // `credited` is ignored on purpose: it is the live credit pass, not a sync, and this page's
      // success line says "watch history is up to date", which that pass never did.
    },
  });

  // Every job's action lives here rather than inside its panel: the button is on the ROW, which
  // stays visible when the panel is closed.
  const invalidateJobs = () =>
    queryClient.invalidateQueries({ queryKey: queryKeys.jobs });
  const syncWatched = useMutation({
    mutationFn: api.syncWatched,
    onSettled: invalidateJobs,
  });
  // The stream replays nothing, so a dropped connection loses `sync.finished`. A catalogue answer
  // newer than the last progress event that shows the job idle means the run is over. Adjusted during
  // render, as React asks for state that follows from newer data.
  const history = catalog.data?.find((e) => e.kind === "sync.history");
  if (
    watchedProgress !== null &&
    history !== undefined &&
    history.running + history.queued === 0 &&
    catalog.dataUpdatedAt > watchedProgress.heardAt
  ) {
    setWatchedProgress(null);
    setFinishMissed(true);
  }
  const syncUsers = useMutation({
    mutationFn: api.syncUsers,
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.users });
      invalidateJobs();
    },
  });
  // Preview first, then act. Converge only ever REMOVES visibility so a live pass is never unsafe,
  // but "press a button, we silently rewrite every library" is the wrong default.
  const driftPreview = useMutation({
    mutationFn: () => api.runJob("sync.check", { dry_run: true }),
    onSettled: invalidateJobs,
  });
  const driftFix = useMutation({
    // `confirmed` is what authorises the DELETE half. The scheduled pass and the preview both omit
    // it, so an unattended run demotes and reports what it would remove — only this button, pressed
    // after reading that, can destroy a collection.
    mutationFn: () => api.runJob("sync.check", { confirmed: true }),
    // A failed or queued fix is a 200 too. Keep the findings until it has really run.
    onSuccess: (job) => {
      if (job.status === "done" && !job.error) driftPreview.reset();
    },
    onSettled: invalidateJobs,
  });
  const backupNow = useMutation({
    mutationFn: api.createBackup,
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.backups });
      invalidateJobs();
    },
  });
  // Foreground, unlike the privacy pass: this one deletes rows from Shortlist's own SQLite and comes
  // back in well under a second, so waiting for the real "pruned N runs" line beats a toast that
  // only says it started. It takes no arguments — the retention limits come from settings.
  const pruneNow = useMutation({
    mutationFn: () => api.runJob("maintenance.prune", {}),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: queryKeys.runs });
      invalidateJobs();
    },
  });

  const entries = catalog.data ?? [];
  const byKind = Object.fromEntries(entries.map((e) => [e.kind, e]));
  const entryFor = (kind: string) => byKind[kind] ?? pendingEntry(kind);
  // Every job someone can start, in the catalogue's order, so a new one can't be left without a row.
  // With no catalogue (it failed to load) the known ones keep their buttons.
  const upkeep = catalog.data
    ? entries.filter((e) => e.manual)
    : Object.keys(PENDING_LABELS).map(pendingEntry);
  // Automatic jobs are queued by the mutation that knows their target (disabling someone, renaming
  // a row), so no button may start them.
  const automatic = entries.filter((e) => !e.manual);
  const running = entries.reduce((sum, e) => sum + e.running, 0);
  const queued = entries.reduce((sum, e) => sum + e.queued, 0);
  const activeLabel = [running > 0 ? `${running} running` : null, queued > 0 ? `${queued} queued` : null]
    .filter(Boolean)
    .join(", ");

  // The same "why is this queued" explanation the activity popover gives, on the row's status
  // — the maintainer looks at both, and "Queued" alone explains nothing.
  const writesPlexFor = useWritesPlex();
  const runActive = useRunActive(queued > 0);
  const queuedTitleFor = (kind: string): string | undefined =>
    entryFor(kind).queued > 0
      ? queuedReason(writesPlexFor(kind), runActive).title
      : undefined;

  const watchedRunning = watchedProgress !== null;
  const { orphans } = driftFindings(driftPreview.data);

  return (
    <div className="space-y-5">
      <DeleteOrphansDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        orphans={orphans}
        driftFix={driftFix}
      />
      <NightlyRunCard />

      <FailedJobsAlert catalog={entries} onSee={() => showHistory("failed")} />
      {activeLabel && (
        <button
          type="button"
          onClick={() => showHistory()}
          className="rounded text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          title="See which jobs are running"
        >
          {activeLabel}
        </button>
      )}

      {catalog.isError && (
        <MutationAlert
          error={catalog.error}
          fallback="Couldn't load the job list. Try again."
          onRetry={() => catalog.refetch()}
        />
      )}

      {catalog.isPending ? (
        <Skeleton className="h-72 w-full" />
      ) : (
        <div className="space-y-5">
          <section className="space-y-2">
            <h2 className="px-1 text-sm font-semibold">Upkeep</h2>
            <div className="divide-y overflow-hidden rounded-xl border bg-card">
              {upkeep.map((entry) => {
                const row: RowProps = {
                  entry,
                  unknown: !catalog.data,
                  queuedTitle: queuedTitleFor(entry.kind),
                  panel: <SchedulePanel entry={entry} />,
                };
                switch (entry.kind) {
                  case "sync.users":
                    return (
                      <JobRow
                        key={entry.kind}
                        {...row}
                        action={{
                          label: "Run",
                          run: () => syncUsers.mutate(),
                          pending: syncUsers.isPending,
                        }}
                        live={
                          syncUsers.isPending || syncUsers.isError || syncUsers.data ? (
                            <SyncUsersLive syncUsers={syncUsers} usersProgress={usersProgress} />
                          ) : null
                        }
                      />
                    );
                  case "sync.history":
                    return (
                      <JobRow
                        key={entry.kind}
                        {...row}
                        action={{
                          label: "Run",
                          run: () => {
                            setFinishMissed(false);
                            syncWatched.mutate();
                          },
                          pending: syncWatched.isPending || watchedRunning,
                        }}
                        live={
                          watchedRunning ||
                          syncWatched.isError ||
                          watchedResult ||
                          (syncWatched.isSuccess && !finishMissed) ? (
                            <SyncWatchedLive
                              syncWatched={syncWatched}
                              watchedProgress={watchedProgress}
                              watchedResult={watchedResult}
                            />
                          ) : null
                        }
                      />
                    );
                  case "sync.check":
                    return (
                      <JobRow
                        key={entry.kind}
                        {...row}
                        action={{
                          // Not "Check for drift": "drift" is our word for it, not anyone else's, and
                          // the button has to read as the safe half of a two-step — this one only looks.
                          label: "Run",
                          run: () => driftPreview.mutate(),
                          pending: driftPreview.isPending,
                        }}
                        // The preview's verdict is live, NOT panel: a result you have to expand a row
                        // to read is a result you won't read, and the Fix button hangs off it.
                        live={
                          driftPreview.isError ||
                          driftFix.isError ||
                          driftPreview.data ||
                          driftFix.data ? (
                            <DriftLive
                              driftPreview={driftPreview}
                              driftFix={driftFix}
                              onConfirmDelete={() => setConfirmDelete(true)}
                            />
                          ) : null
                        }
                      />
                    );
                  case "backup.take":
                    return (
                      <JobRow
                        key={entry.kind}
                        {...row}
                        action={{
                          label: "Run",
                          run: () => backupNow.mutate(),
                          pending: backupNow.isPending,
                        }}
                        live={
                          backupNow.isError || backupNow.isSuccess ? (
                            <BackupLive backupNow={backupNow} />
                          ) : null
                        }
                        panel={<BackupPanel />}
                      />
                    );
                  case "maintenance.prune":
                    return (
                      <JobRow
                        key={entry.kind}
                        {...row}
                        action={{
                          label: "Run",
                          run: () => pruneNow.mutate(),
                          pending: pruneNow.isPending,
                        }}
                        live={
                          pruneNow.isError || pruneNow.data ? (
                            <PruneLive pruneNow={pruneNow} />
                          ) : null
                        }
                      />
                    );
                  default:
                    return <QueuedJobRow key={entry.kind} {...row} />;
                }
              })}
            </div>
          </section>

          {/* Row schedules were the ONLY thing the separate Timeline tab showed that this list didn't
              — every job already carries its own next-run. Listing them here makes Jobs the single
              answer to "what runs on a timer", instead of two pages that each held half of it. */}
          <RowSchedules />

          {automatic.length > 0 && (
            <details className="group overflow-hidden rounded-xl border bg-card">
              <summary className="flex cursor-pointer list-none items-center gap-2.5 px-3 py-3 text-sm font-medium [&::-webkit-details-marker]:hidden">
                <ChevronRight
                  className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90"
                  aria-hidden="true"
                />
                Other background work
              </summary>
              <div className="divide-y border-t">
                {automatic.map((entry) => (
                  <JobRow key={entry.kind} entry={entry} queuedTitle={queuedTitleFor(entry.kind)} />
                ))}
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
