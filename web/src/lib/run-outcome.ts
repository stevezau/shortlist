import type { RunFinishedEvent } from "@/lib/types";

/** What a finished run's status MEANS, in one place.
 *
 * A run ends three ways, and two of them are not failures. Computing `status !== "ok"` (header pill,
 * wizard first-run panel) would tell an owner who had just pressed Stop that their run had *failed* — and, in the wizard, that "no rows were built". Neither is true.
 * Stop is cooperative: the engine takes no NEW users but still runs the privacy merge and the promote
 * for everyone already delivered. A restart is not: rows it delivered stay unpromoted until a later run.
 *
 * Kept as a function over the raw status rather than a boolean per caller, because a boolean is
 * exactly what collapses three outcomes into two.
 */
type RunOutcome = "ok" | "stopped" | "failed";

export function runOutcome(status: RunFinishedEvent["status"]): RunOutcome {
  if (status === "ok") return "ok";
  // `aborted` covers both a run the owner stopped and one a restart cut short (`main.py` marks those
  // at startup). Anything else that is not "ok" is a genuine failure.
  return status === "aborted" ? "stopped" : "failed";
}
