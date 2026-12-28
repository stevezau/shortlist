import { Loader2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { jobTransitions, statusMap, useJobActivity, useJobLabels } from "@/lib/jobs/job-activity";
import type { Job } from "@/lib/types";

/** How long "it started" stays up. The job can take minutes, and the message may sit on a button. */
const STARTED_MS = 5_000;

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

/** Whether a job gets a toast. One rule for starting and finishing, so nothing is announced as started
 *  and then never heard of again. */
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

/** Two ids, not one updated in place: an update that lands while the first message is fading out goes with it. */
const startedId = (job: Job) => `job-${job.id}`;
const endedId = (job: Job) => `job-${job.id}-ended`;

/**
 * A toast when background work starts or finishes. Call it once, in the app shell: two callers would
 * announce everything twice.
 *
 * The gap this closes: automatic jobs — the cleanup when you disable someone, the hide when you
 * pause them, the reconcile when you change a row — had NO enqueue-time feedback at all. You did a thing, and nothing visibly happened until you thought to open the Jobs page.
 */
export function useJobToasts(): void {
  const query = useJobActivity();
  const labelFor = useJobLabels();
  // What we announced last poll. A ref, not state: it must not itself trigger a render, and the
  // very first poll seeds it silently — announcing a server's entire recent history on page load
  // would be a wall of toasts for work that finished yesterday.
  const seen = useRef<Map<number, Job["status"]> | null>(null);

  useEffect(() => {
    if (!query.data) return;
    const previous = seen.current;
    seen.current = statusMap(query.data);
    if (previous === null) return; // first poll: seed only
    const { started, finished, failed } = jobTransitions(previous, query.data);
    for (const job of started) {
      const { scheduled, automatic } = job.payload ?? {};
      // Shortlist started this one, not the person looking at the page; the header count still
      // shows it. Its outcome is announced only when it changed something (the server drops a quiet one).
      if (scheduled === true || automatic === true || !shouldAnnounce(job)) continue;
      // No "Running in the background" — the spinner already says that, and repeating it on every
      // toast stacked identical second lines that carried no information. The TARGET does: a
      // cleanup for one person reads very differently from one for forty.
      // Not `toast.loading`: sonner never times that one out, and gives it no close button. The header count
      // shows the job for as long as it runs.
      toast(`${labelFor(job.kind)}…`, {
        id: startedId(job),
        description: jobTarget(job),
        icon: <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden />,
        duration: STARTED_MS,
      });
    }
    for (const job of finished) {
      // The page that caused these already said what was happening, by name — "Turning off sarah…"
      // then "sarah is off". Announcing the machinery behind it as well ("Remove a disabled person's
      // rows · Removed 0 row(s) for sarah") is a second, vaguer toast for one decision. Failures
      // still speak: nothing else would say the cleanup didn't work.
      if (!shouldAnnounce(job)) continue;
      toast.dismiss(startedId(job));
      toast.success(labelFor(job.kind), {
        id: endedId(job),
        description: job.detail || undefined,
      });
    }
    for (const job of failed) {
      toast.dismiss(startedId(job));
      toast.error(labelFor(job.kind), {
        id: endedId(job),
        description: job.error || "Open Jobs for the details.",
      });
    }
  }, [query.data, labelFor]);
}
