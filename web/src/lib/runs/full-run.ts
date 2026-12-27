import type { Collection, Run } from "@/lib/types";

/** The newest run of every row for every person that is queued or running. A dry run, a run limited to some
 *  people or rows, and a refresh after a watch don't count: pressing Run now would still add something.
 *  A scheduled run names its rows, so one that names every switched-on row counts. */
export function fullRunInFlight(runs: Run[] | undefined, rows: Collection[] | undefined): Run | undefined {
  const enabled = (rows ?? []).filter((row) => row.enabled).map((row) => row.id);
  return runs?.find((run) => {
    const asked = run.stats?.requested as
      | { user_ids?: number[] | null; collection_ids?: number[] | null }
      | undefined;
    if (run.finished_at || run.dry_run || !asked || asked.user_ids) return false;
    const named = asked.collection_ids;
    return !named || (enabled.length > 0 && enabled.every((id) => named.includes(id)));
  });
}
