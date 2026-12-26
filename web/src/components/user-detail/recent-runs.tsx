import { Link } from "react-router";

import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { plural } from "@/lib/format";
import { useUserRuns, useUserRunsSummary } from "@/lib/queries";
import type { UserRunSummary } from "@/lib/types";
import { cn } from "@/lib/utils";
import { dayTime } from "@/lib/when";

/** How this person fared in a run, in their words — not the run's.
 *
 *  A run is server-wide: its status says whether the RUN succeeded, which tells you nothing about
 *  whether this person got a row. `skipped` with a reason is a normal, healthy outcome. */
const OUTCOME: Record<string, string> = {
  ok: "Built",
  cold_start: "Little history",
  skipped: "Skipped",
  error: "Failed",
  pending: "Pending",
};

/** Rows built in a run, counting a row in two libraries twice, as Plex holds them. */
function rowsBuilt(run: UserRunSummary): number {
  return new Set(run.picks.map((pick) => `${pick.collection_slug}|${pick.section_key}`)).size;
}

const NUMBER = "tabular-nums max-sm:text-xs max-sm:text-muted-foreground sm:text-right";

function RunLine({ run, userSlug }: { run: UserRunSummary; userSlug: string }) {
  const added = run.diff.added?.length ?? 0;
  const removed = run.diff.removed?.length ?? 0;
  const rows = rowsBuilt(run);
  const fine = run.status === "ok" && !run.error;
  const when = run.finished_at ?? run.started_at;

  return (
    <TableRow className="relative flex flex-wrap items-baseline gap-x-2 px-4 py-3 sm:table-row sm:p-0 [&>td]:p-0 sm:[&>td]:px-4 sm:[&>td]:py-2.5">
      <TableCell className="max-sm:basis-full">
        {/* Stretched over the line: the whole run opens at this person. */}
        <Link
          to={`/runs/${run.run_id}?user=${encodeURIComponent(userSlug)}`}
          className="font-medium after:absolute after:inset-0 hover:underline"
          aria-label={`Run #${run.run_id}, ${when ? dayTime(when) : "not finished"}`}
        >
          {when ? dayTime(when) : `Run #${run.run_id}`}
        </Link>
      </TableCell>
      <TableCell className="min-w-0 text-xs text-muted-foreground max-sm:basis-full max-sm:empty:hidden">
        {!fine && (
          <span className={cn("font-medium", run.status === "error" ? "text-destructive-text" : "text-foreground")}>
            {OUTCOME[run.status] ?? run.status}
          </span>
        )}
        {run.dry_run && <span className={cn("relative z-10", !fine && "ml-2")} title="Dry run: nothing was written to Plex.">Dry run</span>}
        {run.error ? (
          // Above the stretched link, so the error can be selected and copied.
          <div className="relative z-10 w-fit">
            <p>Couldn&rsquo;t build this person&rsquo;s row. Include this error when reporting it:</p>
            <p className="break-all font-mono text-destructive-text">{run.error}</p>
          </div>
        ) : (
          run.reason && <p>{run.reason}</p>
        )}
      </TableCell>
      <TableCell className={NUMBER}>
        {rows.toLocaleString()}
        <span className="sm:hidden"> {rows === 1 ? "row" : "rows"},</span>
      </TableCell>
      <TableCell className={NUMBER}>
        {added.toLocaleString()}
        <span className="sm:hidden"> added,</span>
      </TableCell>
      <TableCell className={NUMBER}>
        {removed.toLocaleString()}
        <span className="sm:hidden"> removed</span>
      </TableCell>
    </TableRow>
  );
}

/**
 * The runs that included this person, each showing THEIR outcome.
 *
 * Runs are server-wide, so this is deliberately explicit about being a filtered view: the footer
 * names how many runs it isn't showing, otherwise six entries read as "the server has run 6 times".
 */
export function RecentRuns({
  userId,
  userSlug,
}: {
  userId: number;
  userSlug: string;
}) {
  const query = useUserRuns(userId);
  const summary = useUserRunsSummary(userId);
  const others = summary.data
    ? Math.max(0, summary.data.total - summary.data.included)
    : 0;

  return (
    <QueryBoundary
      query={query}
      skeleton={<Skeleton className="h-32 w-full" />}
      isEmpty={(runs) => runs.length === 0}
      empty={
        <EmptyState
          title="No runs have included this person yet"
          hint="Once a run processes them, each one shows up here with what it changed and why."
        />
      }
    >
      {(runs) => (
        <div className="space-y-3">
          <div className="overflow-hidden rounded-xl border bg-card">
            <Table>
              <TableHeader className="hidden sm:table-header-group">
                <TableRow className="hover:bg-transparent">
                  <TableHead className="px-4">When</TableHead>
                  <TableHead className="px-4">Result</TableHead>
                  <TableHead className="px-4 text-right">Rows</TableHead>
                  <TableHead className="px-4 text-right">Added</TableHead>
                  <TableHead className="px-4 text-right">Removed</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody className="block divide-y sm:table-row-group">
                {runs.map((run) => (
                  <RunLine key={run.run_id} run={run} userSlug={userSlug} />
                ))}
              </TableBody>
            </Table>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
            <p>{others > 0 && <>{plural(others, "other run")} didn&rsquo;t include this person.</>}</p>
            <Link to="/runs" className="hover:text-foreground hover:underline">
              All runs
            </Link>
          </div>
        </div>
      )}
    </QueryBoundary>
  );
}
