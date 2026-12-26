import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Link } from "react-router";

import { CronPicker } from "@/components/fields/cron-picker";
import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { SaveStatus } from "@/components/save-status";
import { Segmented } from "@/components/fields/segmented";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { describeCron } from "@/lib/cron";
import { formatDate, formatSize, settingNumber, settingString, timeAgo } from "@/lib/format";
import { queryKeys, useBuiltInScheduleLabel, useSaveSettings, useSchedule, useSettings } from "@/lib/queries";

const RETENTION_OPTIONS = ["5", "10", "20", "30"];

/** "every day at 3:00 AM" / "every 12 hours, at 17 minutes past": `cron` in the middle of a sentence. */
function describeBackupSchedule(cron: string): string {
  const description = describeCron(cron);
  const first = description.charAt(0);
  if (!first) return "on its schedule";
  return first.toLowerCase() + description.slice(1);
}

/** A backup's file name without the parts every one of them shares. */
function backupLabel(name: string): string {
  return name.replace("shortlist_", "").replace(".db", "");
}

/** Said wherever a restore is offered or waiting: the database decides who may see which rows. */
const RESTORE_RESETS_VISIBILITY = "Restoring also resets who can see which rows to the state in the backup.";

/** When a waiting restore stops being applied: a day after it was asked for (`RESTORE_EXPIRES_AFTER`,
 *  server/services/backup.py). */
function restoreDeadline(requestedAt: string): string {
  return new Date(new Date(requestedAt).getTime() + 24 * 60 * 60 * 1000).toISOString();
}

/** Backups: what's in one, where it lives, how often, how many to keep, and the restore list. */
export function BackupPanel() {
  const queryClient = useQueryClient();
  const settings = useSettings();
  const saveSettings = useSaveSettings();
  const backups = useQuery({
    queryKey: queryKeys.backups,
    queryFn: api.getBackups,
  });
  // A restore is applied when the container next starts, so until then it is a thing that is still to
  // come: said here for as long as it waits, with a way to take it back.
  const pendingRestore = useQuery({
    queryKey: queryKeys.pendingRestore,
    queryFn: api.getPendingRestore,
  });
  const refreshPending = () =>
    queryClient.invalidateQueries({ queryKey: queryKeys.pendingRestore });
  const restore = useMutation({
    mutationFn: api.restoreBackup,
    onSuccess: refreshPending,
  });
  const cancelRestore = useMutation({
    mutationFn: api.cancelRestore,
    onSuccess: refreshPending,
  });
  const [confirmRestore, setConfirmRestore] = useState<string | null>(null);
  const waiting = pendingRestore.data?.pending ?? null;

  const backupCron = settingString(settings.data ?? {}, "backup.cron");
  const blankLabel = useBuiltInScheduleLabel("backup.take");
  // What a blank `backup.cron` runs on. The server's to say, so no copy of it is kept here.
  const defaultCron = useSchedule().data?.jobs.find((job) => job.kind === "backup.take")?.default_cron ?? "";
  const backupMaxKeep = settingNumber(settings.data ?? {}, "backup.max_keep", 10);

  if (settings.isError || backups.isError || pendingRestore.isError) {
    const failed = settings.isError ? settings : backups.isError ? backups : pendingRestore;
    return <ErrorState error={failed.error} onRetry={() => void failed.refetch()} />;
  }
  if (settings.isPending || backups.isPending || pendingRestore.isPending) {
    return (
      <div role="status" aria-label="Loading backups" className="space-y-2">
        <Skeleton className="h-4 w-1/2" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="space-y-1.5 rounded-lg border border-dashed p-3 text-sm text-muted-foreground">
        <p>
          Backups hold settings, rows, people, run history and each
          user&rsquo;s original Plex share filters.
        </p>
        <p>
          Those share filters are the only record of how sharing looked before
          Shortlist. Uninstall needs them.
        </p>
        <p>
          Saved to <span className="font-mono text-xs">/config/backups</span>.{" "}
          <span className="font-mono text-xs">secret.key</span> isn&rsquo;t
          included. Keep a copy, or a restored backup can&rsquo;t read your
          saved keys.
        </p>
      </div>

      <div className="flex flex-wrap items-start gap-4">
        <CronPicker
          value={backupCron}
          blankLabel={blankLabel}
          onChange={(cron) =>
            saveSettings.mutate({ "backup.cron": cron })
          }
        />
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">Keep:</span>
          <Segmented
            ariaLabel="Backups to keep"
            value={String(backupMaxKeep)}
            onChange={(v) => saveSettings.mutate({ "backup.max_keep": Number(v) })}
            options={RETENTION_OPTIONS.map((v) => ({ value: v, label: v }))}
          />
        </div>
      </div>

      <SaveStatus isPending={saveSettings.isPending} isError={saveSettings.isError} error={saveSettings.error} saved={saveSettings.isSuccess} onRetry={() => { if (saveSettings.variables) saveSettings.mutate(saveSettings.variables); }} />

      {waiting && (
        <div
          role="status"
          aria-label="Restore waiting for a restart"
          className="space-y-2 rounded-md border border-warning/40 bg-warning/5 p-3 text-sm"
        >
          <p>
            <span className="font-medium">Restore waiting.</span> Restart the
            container to swap in{" "}
            <span className="font-mono text-xs">
              {backupLabel(waiting.backup)}
            </span>
            ; a copy of the current database is saved first. Shortlist keeps
            running unchanged until then. If it has not restarted by{" "}
            {formatDate(restoreDeadline(waiting.requested_at))} the restore is
            dropped.
          </p>
          <p className="text-muted-foreground">{RESTORE_RESETS_VISIBILITY} Check Rows before restarting.</p>
          <Button
            size="sm"
            variant="outline"
            loading={cancelRestore.isPending}
            onClick={() => cancelRestore.mutate()}
          >
            Cancel the restore
          </Button>
          {cancelRestore.isError && (
            <MutationAlert
              error={cancelRestore.error}
              fallback="Couldn’t cancel the restore. Try again."
            />
          )}
        </div>
      )}

      {restore.isError && (
        <div className="space-y-1">
          <MutationAlert
            error={restore.error}
            fallback="Couldn’t restore that backup. Try again."
          />
          <p className="text-xs text-muted-foreground">
            The backup may have been cleared out by the &ldquo;Keep&rdquo;
            limit above. Reload this page and pick another.
            If it&rsquo;s still listed, check{" "}
            <span className="font-mono">/config</span> is writable and has room,
            then try again. If it keeps failing, restore the file by hand. The{" "}
            <Link
              to="/activity?tab=log"
              className="font-medium underline underline-offset-2"
            >
              Activity log
            </Link>{" "}
            has the reason it gave.
          </p>
        </div>
      )}

      {/* Shown BEFORE the confirm, not after it — the un-hiding happens on the next run, long after
          this screen is closed. */}
      {confirmRestore && (
        <p
          role="alert"
          className="rounded-md border border-warning/40 bg-warning/5 p-2 text-sm"
        >
          {RESTORE_RESETS_VISIBILITY} If you have narrowed a shared row&rsquo;s audience since then, those
          people can see it again after the next run.
        </p>
      )}

      {backups.data && backups.data.length > 0 && (
        <div className="max-h-48 overflow-y-auto rounded border">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-muted/80 text-left text-xs text-muted-foreground">
              <tr>
                <th className="px-3 py-1.5">Backup</th>
                <th className="px-3 py-1.5">Size</th>
                <th className="px-3 py-1.5">When</th>
                <th className="px-3 py-1.5" />
              </tr>
            </thead>
            <tbody>
              {backups.data.map((b) => (
                <tr key={b.name} className="border-t">
                  <td className="px-3 py-1.5 font-mono text-xs">
                    {backupLabel(b.name)}
                  </td>
                  <td className="px-3 py-1.5">{formatSize(b.size_bytes)}</td>
                  <td className="px-3 py-1.5">{timeAgo(b.created_at)}</td>
                  <td className="px-3 py-1.5 text-right">
                    {confirmRestore === b.name ? (
                      <span className="flex items-center justify-end gap-1">
                        <Button
                          size="sm"
                          variant="destructive"
                          className="h-6 px-2 text-xs"
                          loading={restore.isPending}
                          onClick={() =>
                            restore.mutate(b.name, {
                              onSuccess: () => setConfirmRestore(null),
                            })
                          }
                        >
                          Confirm
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-6 px-2 text-xs"
                          onClick={() => setConfirmRestore(null)}
                        >
                          Cancel
                        </Button>
                      </span>
                    ) : (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-2 text-xs"
                        onClick={() => setConfirmRestore(b.name)}
                        aria-label={`Restore the backup from ${formatDate(b.created_at)}`}
                      >
                        Restore
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {backups.data && backups.data.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No backups yet. One is created automatically{" "}
          {describeBackupSchedule(backupCron || defaultCron)}.
        </p>
      )}
    </div>
  );
}
