import { Check, CircleAlert, Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { HeaderPopover } from "./header-popover";
import { Link } from "react-router";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { timeAgo } from "@/lib/format";
import {
  isInFlight,
  jobTransitions,
  queuedReason,
  statusMap,
  useJobActivity,
  useJobLabels,
  useRunActive,
  useWritesPlex,
} from "@/lib/job-activity";
import type { Job } from "@/lib/types";

/** Steps whose SUCCESS is already announced by the page that triggers them, naming the person
 *  and the decision rather than the machinery. Failures are never suppressed. */
const ANNOUNCED_BY_THE_PAGE = new Set([
  "user.cleanup",
  "user.hide",
  "user.restore",
]);

/** Turning a person off or pausing them queues one job of steps: theirs, plus the privacy sync that
 *  goes with it. The roster sync still queues a bare `user.cleanup`. */
function announcedByThePage(job: Job): boolean {
  if (job.kind !== "assistant.converge") return ANNOUNCED_BY_THE_PAGE.has(job.kind);
  const steps = (job.payload?.steps ?? []) as { kind: string }[];
  return (
    steps.some((step) => ANNOUNCED_BY_THE_PAGE.has(step.kind)) &&
    steps.every((step) => ANNOUNCED_BY_THE_PAGE.has(step.kind) || step.kind === "privacy.sync")
  );
}

/** Whether a job gets a toast. One rule for starting and finishing: a loading toast never times
 *  out, so one that no finishing toast replaces stays on screen until a reload. */
function shouldAnnounce(job: Job): boolean {
  return job.status === "failed" || !announcedByThePage(job);
}

/** Who or what a job is acting on, when its payload says. Undefined rather than a filler string:
 *  sonner omits the second line entirely, which reads better than a line that says nothing. */
function jobTarget(job: Job): string | undefined {
  const payload = job.payload ?? {};
  const slug = payload.slug;
  if (typeof slug === "string" && slug) return slug;
  const reason = payload.reason;
  if (typeof reason === "string" && reason) return reason;
  return undefined;
}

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
          <Check className="h-3 w-3 shrink-0 text-success" aria-hidden />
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
 * Live background-work indicator: a count in the header, a popover of what's happening, and a toast
 * when something starts or finishes.
 *
 * The gap this closes: automatic jobs — the cleanup when you disable someone, the hide when you
 * pause them, the reconcile when you change a row — had NO enqueue-time feedback at all. You did a thing, and nothing visibly happened until you thought to open the Jobs page.
 */
/** `align` is which EDGE of the panel is pinned to the button — the same convention as
 *  {@link NotificationBell}. In the w-60 sidebar a w-80 panel pinned right runs off the left of the
 *  screen and its labels are cut in half, so the rail passes "left" to open it rightward into
 *  <main>; the mobile header, where the button sits at the right edge, passes "right". */
export function ActivityIndicator({
  align = "left",
}: {
  align?: "left" | "right";
}) {
  const query = useJobActivity();
  const labelFor = useJobLabels();
  const [open, setOpen] = useState(false);
  // What we announced last poll. A ref, not state: it must not itself trigger a render, and the
  // very first poll seeds it silently — announcing a server's entire recent history on page load
  // would be a wall of toasts for work that finished yesterday.
  const seen = useRef<Map<number, Job["status"]> | null>(null);

  const jobs = query.data ?? [];
  const writesPlexFor = useWritesPlex();

  useEffect(() => {
    if (!query.data) return;
    const previous = seen.current;
    seen.current = statusMap(query.data);
    if (previous === null) return; // first poll: seed only
    const { started, finished, failed } = jobTransitions(previous, query.data);
    for (const job of started) {
      // The timer started this one, not the person looking at the page; the header count still
      // shows it. Its outcome is announced only when it changed something (the server drops a quiet one).
      if (job.payload?.scheduled === true || !shouldAnnounce(job)) continue;
      // No "Running in the background" — the spinner already says that, and repeating it on every
      // toast stacked identical second lines that carried no information. The TARGET does: a
      // cleanup for one person reads very differently from one for forty.
      toast.loading(`${labelFor(job.kind)}…`, {
        id: `job-${job.id}`,
        description: jobTarget(job),
      });
    }
    for (const job of finished) {
      // The page that caused these already said what was happening, by name — "Turning off sarah…"
      // then "sarah is off". Announcing the machinery behind it as well ("Remove a disabled person's
      // rows · Removed 0 row(s) for sarah") is a second, vaguer toast for one decision. Failures
      // still speak: nothing else would say the cleanup didn't work.
      if (!shouldAnnounce(job)) continue;
      toast.success(labelFor(job.kind), {
        id: `job-${job.id}`,
        description: job.detail || undefined,
      });
    }
    for (const job of failed) {
      toast.error(labelFor(job.kind), {
        id: `job-${job.id}`,
        description: job.error || "Open Jobs for the details.",
      });
    }
  }, [query.data, labelFor]);

  const inFlight = jobs.filter(isInFlight);
  // Split rather than one "Running" heading over both: a queued job is NOT running, and heading it
  // that way is exactly what left an operator unable to tell "working" from "stuck".
  const running = jobs.filter((job) => job.status === "running");
  const queued = jobs.filter((job) => job.status === "queued");
  const recent = jobs.filter((job) => !isInFlight(job)).slice(0, 5);
  const runActive = useRunActive(queued.length > 0);

  // Idle: no button, because the Activity nav item already goes to the same place. Returning here,
  // after every hook, keeps this component mounted as the job queue's single observer (the toasts).
  if (inFlight.length === 0) {
    // Unmounting the popover never calls onOpenChange, so it would reopen with the next job.
    if (open) setOpen(false);
    return null;
  }

  return (
    <HeaderPopover open={open} onOpenChange={setOpen} align={align} label="Background work" className="p-3" trigger={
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
          <div className="space-y-3">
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
            className="mt-3 block text-xs text-primary underline-offset-4 hover:underline"
          >
            Open Jobs →
          </Link>
    </HeaderPopover>
  );
}
