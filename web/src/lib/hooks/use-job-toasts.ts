import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { jobTransitions, statusMap, useJobActivity, useJobLabels } from "@/lib/jobs/job-activity";
import { queryKeys } from "@/lib/queries";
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
  const queryClient = useQueryClient();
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
      // The Requests page may be showing the cards this just rewrote.
      if (job.kind === "requests.card_text") void queryClient.invalidateQueries({ queryKey: queryKeys.requests });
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
  }, [query.data, labelFor, queryClient]);
}
