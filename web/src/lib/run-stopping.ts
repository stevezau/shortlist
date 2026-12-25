import type { Run } from "@/lib/types";

/**
 * Whether a run has been asked to stop. `cancelAccepted` is this page's own Stop press; the run's
 * stats remember a press from before a reload, or from another page.
 */
export function isStopping(run: Pick<Run, "stats">, cancelAccepted: boolean): boolean {
  return cancelAccepted || run.stats.cancel_requested === true;
}
