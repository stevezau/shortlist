import { CircleAlert, Loader2 } from "lucide-react";
import { useState } from "react";

import { HeaderPopover } from "./header-popover";
import { Link } from "react-router";

import { Button } from "@/components/ui/button";
import { timeAgo } from "@/lib/format";
import {
  isInFlight,
  queuedReason,
  useJobActivity,
  useJobLabels,
  useRunActive,
  useWritesPlex,
} from "@/lib/jobs/job-activity";
import type { Job } from "@/lib/types";

function JobLine({
  job,
  label,
  queued,
}: {
  job: Job;
  label: string;
  /** Why it's waiting, when `job.status === "queued"` — ignored otherwise. */
  queued?: { text: string; title: string };
}) {
  return (
    <li className="flex items-center justify-between gap-3 py-1 text-sm">
      <span className="flex min-w-0 items-center gap-2">
        {job.status === "running" ? (
          <Loader2
            className="h-3 w-3 shrink-0 animate-spin text-primary"
            aria-hidden
          />
        ) : job.status === "queued" ? (
          <span
            className="h-2 w-2 shrink-0 rounded-full border border-muted-foreground/60"
            aria-hidden
          />
        ) : job.status === "failed" ? (
          <CircleAlert
            className="h-3 w-3 shrink-0 text-destructive-text"
            aria-hidden
          />
        ) : (
          // Finished well: no mark, only the space that keeps the names aligned.
          <span className="h-3 w-3 shrink-0" aria-hidden />
        )}
        <span className="truncate">{label}</span>
      </span>
      <span
        className="shrink-0 text-xs text-muted-foreground"
        title={job.status === "queued" ? queued?.title : undefined}
      >
        {job.status === "queued"
          ? (queued?.text ?? "waiting its turn")
          : job.finished_at
            ? timeAgo(job.finished_at)
            : job.started_at
              ? timeAgo(job.started_at)
              : ""}
      </span>
    </li>
  );
}

/**
 * Live background-work indicator: a count in the header and a popover of what's happening. Display only:
 * the shell mounts one for the phone header and one for the sidebar, so the toasts live in `useJobToasts`.
 */
export function ActivityIndicator({
  align = "left",
}: {
  /** Which EDGE of the panel is pinned to the button — the same convention as {@link NotificationBell}.
   *  In the w-60 sidebar a w-80 panel pinned right runs off the left of the screen and its labels are
   *  cut in half, so the rail passes "left" to open it rightward into <main>; the mobile header, where
   *  the button sits at the right edge, passes "right". */
  align?: "left" | "right";
}) {
  const query = useJobActivity();
  const labelFor = useJobLabels();
  const [open, setOpen] = useState(false);
  const jobs = query.data ?? [];
  const writesPlexFor = useWritesPlex();

  const inFlight = jobs.filter(isInFlight);
  // Split rather than one "Running" heading over both: a queued job is NOT running, and heading it
  // that way is exactly what left an operator unable to tell "working" from "stuck".
  const running = jobs.filter((job) => job.status === "running");
  const queued = jobs.filter((job) => job.status === "queued");
  const recent = jobs.filter((job) => !isInFlight(job)).slice(0, 5);
  const runActive = useRunActive(queued.length > 0);

  // Idle: no button, because the Activity nav item already goes to the same place.
  if (inFlight.length === 0) {
    // Unmounting the popover never calls onOpenChange, so it would reopen with the next job.
    if (open) setOpen(false);
    return null;
  }

  return (
    <HeaderPopover open={open} onOpenChange={setOpen} align={align} label="Background work" trigger={
      <Button
        variant="ghost"
        size="icon"
        aria-expanded={open}
        aria-label={`Background work: ${inFlight.length} in progress`}
        title="Background work"
      >
        <span className="relative inline-flex">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {/* The paired foreground token, not `text-white`: white on `--primary` measures 1.76:1. */}
          <span className="absolute -right-2 -top-2 rounded-full bg-foreground px-1 text-[10px] font-semibold leading-4 text-background">
            {inFlight.length}
          </span>
        </span>
      </Button>
      }>
          <p className="border-b px-3 py-2 text-sm font-medium">Background work</p>
          <div className="space-y-3 px-3 py-2">
            {running.length > 0 && (
              <div>
                <p className="text-sm font-medium text-muted-foreground">
                  Running
                </p>
                <ul>
                  {running.map((job) => (
                    <JobLine
                      key={job.id}
                      job={job}
                      label={labelFor(job.kind)}
                    />
                  ))}
                </ul>
              </div>
            )}
            {queued.length > 0 && (
              <div>
                <p className="text-sm font-medium text-muted-foreground">
                  Queued
                </p>
                <ul>
                  {queued.map((job) => (
                    <JobLine
                      key={job.id}
                      job={job}
                      label={labelFor(job.kind)}
                      queued={queuedReason(
                        writesPlexFor(job.kind),
                        runActive,
                      )}
                    />
                  ))}
                </ul>
              </div>
            )}
            {recent.length > 0 && (
              <div>
                <p className="text-sm font-medium text-muted-foreground">
                  Recent
                </p>
                <ul>
                  {recent.map((job) => (
                    <JobLine
                      key={job.id}
                      job={job}
                      label={labelFor(job.kind)}
                    />
                  ))}
                </ul>
              </div>
            )}
          </div>
          <Link
            to="/activity?tab=jobs"
            onClick={() => setOpen(false)}
            className="block border-t px-3 py-2 text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
          >
            Open Jobs
          </Link>
    </HeaderPopover>
  );
}
