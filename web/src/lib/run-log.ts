import type { RunLogEntry } from "@/lib/types";

/** Whether a stage event belongs to this run — the one predicate both the log merge and the
 *  "should this page refetch" check are built from, so they can't drift apart (a stray event
 *  tagged for another run must never trigger either). An event with no `run_id` belongs to the
 *  single in-flight run. */
export function stageBelongsToRun(
  entry: { run_id?: number | null },
  runId: number,
): boolean {
  return entry.run_id == null || entry.run_id === runId;
}

/**
 * Merge new stage events into a run's activity log, dropping duplicates and events for other runs.
 *
 * Both the seed snapshot and the live SSE stream flow through here, so an event captured by both
 * appears once, and a stray event tagged for a different run never pollutes this feed. An event with
 * no `run_id` belongs to the single in-flight run and is kept. `seq`, a per-run counter the server stamps,
 * is both the identity and the order: several lines land in the same millisecond, so a timestamp is neither.
 */
export function mergeRunLog(
  prev: RunLogEntry[],
  incoming: RunLogEntry[],
  runId: number,
): RunLogEntry[] {
  const seen = new Set(prev.map((entry) => entry.seq));
  const added: RunLogEntry[] = [];
  for (const entry of incoming) {
    if (!stageBelongsToRun(entry, runId)) continue;
    if (seen.has(entry.seq)) continue;
    seen.add(entry.seq);
    added.push(entry);
  }
  if (added.length === 0) return prev;
  return [...prev, ...added].sort((a, b) => a.seq - b.seq);
}
