import { Fragment } from "react";
import { Link } from "react-router";

import { Skeleton } from "@/components/ui/skeleton";
import { themedName } from "@/lib/rows/collections";
import { describeCron } from "@/lib/cron";
import { timeUntil } from "@/lib/format";
import { useCollections, useSchedule } from "@/lib/queries";
import { resolveRowName } from "@/lib/runs/run-rows";

/**
 * The rows that build on a timer, listed alongside the jobs that do.
 *
 * Row schedules were the only thing the separate Timeline page showed that the Jobs list didn't —
 * every job already carries its own next-run — so keeping them apart meant two pages each holding
 * half the answer to "what runs overnight". Rows are grouped by shared cron exactly as the scheduler
 * groups them: one trigger builds all of them, so listing them per row would imply N timers where
 * there is one.
 *
 * The SCHEDULE leads, because the schedule is what a group is. Row names comma-joined into one
 * truncating line would put the group's identity in the small print and make the rows themselves
 * unreadable and unclickable, so each row is its own link into its own editor.
 *
 * Read-only on purpose. A row's schedule is edited in the row editor, so the cron has exactly one
 * owner and can never be validated two different ways.
 */
export function RowSchedules() {
  const query = useSchedule();
  // The schedule sends a row's template only, so an AI row's theme comes from the row itself.
  const collections = useCollections();
  const groups = (query.data?.rows ?? []).filter((entry) => entry.cron);
  const heading = <h2 className="px-1 text-sm font-semibold">Rows</h2>;

  // Loading, a failed fetch and "genuinely nothing on its own schedule" all produced an empty list
  // and rendered nothing at all — three different situations collapsed into one blank space, so a
  // broken schedule endpoint looked exactly like a server with no per-row schedules. Absent is a
  // legitimate answer here (most installs have none), so it stays silent; the other two do not.
  if (query.isPending) {
    return (
      <section className="space-y-2">
        {heading}
        <Skeleton className="h-16 w-full" />
      </section>
    );
  }
  if (query.isError) {
    return (
      <section className="space-y-2">
        {heading}
        <p className="text-sm text-destructive-text" role="alert">
          Couldn&rsquo;t load row schedules.{" "}
          <button
            type="button"
            className="underline underline-offset-2"
            onClick={() => query.refetch()}
          >
            Try again
          </button>
        </p>
      </section>
    );
  }
  if (groups.length === 0) return null;

  return (
    <section className="space-y-2">
      {heading}

      <div className="divide-y overflow-hidden rounded-xl border bg-card">
        {groups.map((entry) => (
          <div key={entry.cron} className="space-y-1 px-3 py-2.5 text-sm">
            <p className="flex flex-wrap items-baseline gap-x-3">
              <span className="font-medium">{describeCron(entry.cron) || entry.cron}</span>
              {entry.next_run && <span className="text-muted-foreground">{timeUntil(entry.next_run)}</span>}
            </p>
            {/* One link per row, to that row's own editor. */}
            <p className="text-muted-foreground">
              {(entry.rows ?? []).map((row, index, rows) => {
                const template = row.name || row.slug;
                const collection = collections.data?.find((c) => c.id === row.id);
                const name =
                  resolveRowName(collection ? themedName(collection, template) : template, {
                    user: "each person",
                  }) || row.slug;
                return (
                  <Fragment key={row.id}>
                    {index > 0 && (index === rows.length - 1 ? " and " : ", ")}
                    <Link
                      to={`/rows/${row.id}`}
                      title={`Edit ${name}`}
                      className="break-words rounded hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {name}
                    </Link>
                  </Fragment>
                );
              })}
            </p>
          </div>
        ))}
      </div>
    </section>
  );
}
