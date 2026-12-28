import { Link, useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { describeCron } from "@/lib/cron";
import { latestFinishedRun, nextRowRun } from "@/lib/dashboard-status";
import { plural, timeAgo, timeUntil } from "@/lib/format";
import { useRecentRuns, useSchedule, useStartRun } from "@/lib/queries";
import { runHealth } from "@/lib/runs/run-status";
import { cn } from "@/lib/utils";

/**
 * The nightly rows run, first on the Jobs tab: it is the product's core job, and the upkeep jobs
 * below only keep it tidy. Everything here is read from the schedule and the last finished run; "Run now" is the dashboard's own run, opened on arrival.
 */
export function NightlyRunCard() {
  const schedule = useSchedule();
  const runs = useRecentRuns();
  const startRun = useStartRun();
  const navigate = useNavigate();

  const next = nextRowRun(schedule.data);
  const last = latestFinishedRun(runs.data);
  const health = last ? runHealth(last) : null;

  const plan = schedule.isError
    ? "Couldn’t read the schedule"
    : next
      ? `${describeCron(next.cron) || next.cron}, next ${timeUntil(next.at)}`
      : "No row has a schedule";

  // A clean run is just a link and its time; anything else is said in words.
  const when = last?.finished_at ? timeAgo(last.finished_at) : last ? `#${last.id}` : "";
  const lastResult = health?.tone === "error" || health?.tone === "neutral"
    ? `Last run ${health.label.toLowerCase()} ${when}`
    : `Last run ${when}`;

  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <h2 className="text-xl font-semibold">Nightly rows run</h2>
            {schedule.isPending ? (
              <Skeleton className="h-5 w-72 max-w-full" />
            ) : (
              <p className="text-sm text-muted-foreground">{plan}</p>
            )}
            {last && (
              <p className="text-sm">
                <Link
                  to={`/runs/${last.id}`}
                  className={cn(
                    "underline underline-offset-4",
                    health?.tone === "error" ? "text-destructive-text" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {lastResult}
                  {health?.tone === "warn" && (
                    <>
                      , <span className="text-warning">{plural(health.warnings, "warning")}</span>
                    </>
                  )}
                </Link>
              </p>
            )}
            {runs.isError && <p className="text-sm text-destructive-text">Couldn’t read the last run</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button asChild variant="outline">
              <Link to="/rows">Change schedule</Link>
            </Button>
            <Button
              loading={startRun.isPending}
              onClick={() => startRun.mutate({}, { onSuccess: (created) => navigate(`/runs/${created.run_id}`) })}
            >
              Run now
            </Button>
          </div>
        </div>
        {startRun.isError && (
          <MutationAlert
            error={startRun.error}
            fallback="Couldn’t start the run. Try again."
          />
        )}
      </CardContent>
    </Card>
  );
}
