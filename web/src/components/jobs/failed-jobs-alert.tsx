import { Button } from "@/components/ui/button";
import { plural } from "@/lib/format";
import { useDismissNotification, useNotifications } from "@/lib/queries";
import type { JobCatalogEntry } from "@/lib/types";

/**
 * The failures no later success has made good, as the bell counts them. Dismissing here dismisses the bell's
 * alert and the other way round: both go by the alert id the server sends, which changes with a later failure and brings both back.
 */
export function FailedJobsAlert({ catalog, onSee }: { catalog: JobCatalogEntry[]; onSee?: () => void }) {
  const notifications = useNotifications();
  const dismiss = useDismissNotification();

  const failed = catalog.reduce((sum, entry) => sum + entry.failed, 0);
  const id = catalog.find((entry) => entry.failed_alert_id)?.failed_alert_id;
  // Unread dismissals show the alert: a failure is never hidden on a guess.
  if (failed === 0 || !id || notifications.data?.dismissed.includes(id)) return null;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
      <p role="alert" className="text-destructive-text">
        {plural(failed, "job")} failed and {failed === 1 ? "has" : "have"} not succeeded since.
      </p>
      {onSee && (
        <button
          type="button"
          onClick={onSee}
          className="rounded text-foreground underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          See what failed
        </button>
      )}
      <Button variant="outline" size="sm" loading={dismiss.isPending} onClick={() => dismiss.mutate(id)}>
        Dismiss
      </Button>
    </div>
  );
}
