import { ChevronRight } from "lucide-react";
import { useState } from "react";

import { JobHistory } from "@/components/jobs/job-history";
import { Button } from "@/components/ui/button";
import { timeAgo, timeUntil } from "@/lib/format";
import { cn } from "@/lib/utils";
import { jobDuration } from "@/lib/jobs/job-status";
import type { JobCatalogEntry } from "@/lib/types";

/**
 * When the job last ran, or what it is doing now. A success carries no badge; only a failure is coloured.
 */
function LastRun({
  entry,
  queuedTitle,
}: {
  entry: JobCatalogEntry;
  /** Why it's queued, when it is — the fuller explanation the line has no room for. */
  queuedTitle?: string;
}) {
  if (entry.running + entry.queued > 0) {
    const queued = entry.running === 0;
    return (
      <span className="flex items-center gap-1.5 font-medium text-primary" title={queued ? queuedTitle : undefined}>
        <span aria-hidden="true" className="size-1.5 animate-pulse rounded-full bg-primary" />
        {queued ? "Queued" : "Running"}
      </span>
    );
  }
  const last = entry.last;
  if (!last) return <span>never run</span>;
  const when = last.created_at ? timeAgo(last.created_at) : "";
  if (last.status === "failed") {
    return <span className="font-medium text-destructive-text">Failed {when}</span>;
  }
  return <span>{when || "done"}</span>;
}

/**
 * One job as a single line: its name, when it last ran, when it runs next, and Run. What it does, what it
 * changes, its settings and its history are one click away.
 */
export function JobRow({
  entry,
  action,
  live,
  panel,
  queuedTitle,
  unknown = false,
}: {
  entry: JobCatalogEntry;
  /** The row's primary action. Absent for automatic jobs — nothing here may start those. */
  action?: { label: string; run: () => void; pending: boolean };
  /** Live progress, shown under the line WITHOUT expanding — a running job must be visible while
   *  the row is collapsed, or pressing Run looks like it did nothing. */
  live?: React.ReactNode;
  /** Settings and results for this job, revealed on expand. */
  panel?: React.ReactNode;
  /** Why this job's kind is queued right now, when it is — see {@link LastRun}. */
  queuedTitle?: string;
  /** The catalogue could not be read, so "never run" would be a guess. */
  unknown?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const last = entry.last;
  const nextRun =
    entry.scheduled && entry.next_run
      ? timeUntil(entry.next_run)
      : entry.schedule_optional
        ? "Not scheduled"
        : "";

  return (
    <div className={cn(open && "bg-muted/30")} data-testid={`job-${entry.kind}`}>
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 px-3 py-2.5 sm:grid-cols-[minmax(0,1fr)_9rem_8rem_6.5rem]">
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          className="col-start-1 row-start-1 flex min-h-8 min-w-0 items-center gap-2.5 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChevronRight
            aria-hidden="true"
            className={`size-4 shrink-0 text-muted-foreground transition-transform ${open ? "rotate-90" : ""}`}
          />
          <span className="text-sm font-medium">{entry.label}</span>
        </button>

        {/* One muted line under the name on a phone; two columns from `sm`. */}
        <div className="col-start-1 row-start-2 flex flex-wrap items-center gap-x-3 pl-[1.625rem] text-sm text-muted-foreground sm:contents">
          <div className="sm:col-start-2 sm:row-start-1">
            {!unknown && <LastRun entry={entry} queuedTitle={queuedTitle} />}
          </div>
          <div className="tabular-nums sm:col-start-3 sm:row-start-1">{nextRun}</div>
        </div>

        {action && (
          <Button
            size="sm"
            variant="outline"
            className="col-start-2 row-span-2 row-start-1 justify-self-end sm:col-start-4 sm:row-span-1 sm:w-full"
            loading={action.pending}
            onClick={action.run}
            // "Run" several times over is useless to a screen reader; the name says which job.
            aria-label={`${action.label}: ${entry.label}`}
          >
            {action.label}
          </Button>
        )}
      </div>

      {/* Callers must pass null, not an element whose children are all conditional — this wrapper
          carries padding, so an "empty" live slot leaves dead space under the row for ever. */}
      {live && (
        <div data-testid="job-live" className="px-3 pb-3">
          {live}
        </div>
      )}

      {open && (
        <div className="space-y-4 px-3 pb-4 pl-10 pt-1 max-sm:pl-3">
          {/* Paragraph breaks are meaningful in these — the server writes "\n\n" between "what it
              does" and "when it runs", and rendering them as one block ran the two together. */}
          <div className="space-y-2">
            {entry.description
              .split("\n\n")
              .filter(Boolean)
              .map((paragraph) => (
                <p key={paragraph} className="text-sm text-muted-foreground">
                  {paragraph}
                </p>
              ))}
          </div>
          {/* A job with no button has to say what DOES start it, or the row reads as broken — and a
              job that has one still needs it whenever something ELSE also queues it. "Why did this
              run at 3am when I never pressed it?" was unanswerable for the manual kinds, because
              their trigger text was written and then never rendered. */}
          {entry.trigger && (
            <p className="text-sm text-muted-foreground">{entry.trigger}</p>
          )}

          {panel}

          {/* The error wins over the detail line: a failure's reason is the point of looking. */}
          {last?.error ? (
            <p className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-sm text-destructive-text">
              {last.error}
            </p>
          ) : last?.detail ? (
            <div className="text-sm">
              <p>
                <span className="text-muted-foreground">Last run: </span>
                {last.detail}
              </p>
              {jobDuration(last) && <p className="text-muted-foreground">Took {jobDuration(last)}</p>}
            </div>
          ) : null}

          <div>
            <button
              type="button"
              onClick={() => setHistoryOpen(!historyOpen)}
              aria-expanded={historyOpen}
              className="flex items-center gap-1.5 rounded text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <ChevronRight
                aria-hidden="true"
                className={`size-4 transition-transform ${historyOpen ? "rotate-90" : ""}`}
              />
              Previous runs
              {entry.total > 0 && (
                <span className="tabular-nums">({entry.total})</span>
              )}
            </button>
            {/* Fetched only when opened: a page of rows must not fire one history request each. */}
            {historyOpen && (
              <div className="pt-2">
                <JobHistory kind={entry.kind} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
