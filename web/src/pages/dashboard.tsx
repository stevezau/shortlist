import { Play } from "lucide-react";
import { Link, useNavigate } from "react-router";

import { DashboardStatus } from "@/components/dashboard/dashboard-status";
import { FirstRunPanel } from "@/components/dashboard/first-run-panel";
import { ImpactReport } from "@/components/dashboard/impact-report";
import { PrivacyCallout } from "@/components/dashboard/privacy-callout";
import { ReportSkeleton } from "@/components/dashboard/report-skeleton";
import { GuideCard } from "@/components/guide/guide-card";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { nextRowRun } from "@/lib/dashboard-status";
import { fullRunInFlight } from "@/lib/runs/full-run";
import { userState } from "@/lib/people/user-state";
import { usePrivacyGlance } from "@/lib/privacy/privacy-attention";
import {
  useCollections,
  useRecentRuns,
  useReport,
  useSchedule,
  useStartRun,
  useUsers,
} from "@/lib/queries";

/**
 * The dashboard opens on last night's run and whether every row is still private, then the Impact
 * report: what Shortlist put in people's rows and how much of it they watched.
 *
 * Before anything has run AND nothing has been delivered, it is one panel that builds everyone's rows
 * instead — an empty report there only said "nothing yet" in six places. Both conditions, because
 * clearing run history keeps every delivered pick (and the report built from them): a server with
 * rows on Plex is not a first run just because its history was emptied.
 *
 * "Is anything wrong" is still the notification bell's job; the strip states facts, not alerts.
 */
export function DashboardPage() {
  const report = useReport();
  const runs = useRecentRuns();
  const privacy = usePrivacyGlance();
  const schedule = useSchedule();
  const users = useUsers();
  const collections = useCollections();
  const startRun = useStartRun();
  const navigate = useNavigate();

  // Not `isPending` alone: a failed report is fetched again when the Impact report mounts, which makes it
  // pending again, and swapping that report for the skeleton would remount it and refetch for ever.
  const loading = report.isPending && report.errorUpdateCount === 0;
  const firstRun =
    report.data !== undefined && report.data.runs.last_finished === null && report.data.first_pick === null;
  const pending = startRun.isPending ? (startRun.variables?.dry_run ? "dry" : "run") : null;
  // The same mutation the Runs page uses, then straight to the run — the Rows page's Run button does
  // the same, so pressing it from here never leaves the owner wondering whether anything started.
  const start = (dryRun: boolean) =>
    startRun.mutate(dryRun ? { dry_run: true } : {}, {
      onSuccess: (created) => navigate(`/runs/${created.run_id}`),
    });
  const inFlight = fullRunInFlight(runs.data, collections.data);
  const enabled = (users.data ?? []).filter((user) => userState(user) !== "off" && !user.departed);

  return (
    <div className="space-y-6">
      <PageHeader
        className="mb-0"
        title="Dashboard"
        actions={
          // The first-run panel carries these itself; one filled-amber button per screen.
          // A failed report does not stop a run being started.
          !loading &&
          !firstRun &&
          (inFlight ? (
            <Button asChild variant="outline">
              <Link to={`/runs/${inFlight.id}`}>See the run</Link>
            </Button>
          ) : (
            <Button onClick={() => start(false)} loading={pending !== null}>
              {pending === null && <Play aria-hidden="true" />}
              Run now
            </Button>
          ))
        }
      />

      {/* A refused or failed start says why in plain English (PMS too old, Plex unreachable). */}
      {startRun.isError && (
        <MutationAlert
          error={startRun.error}
          fallback="Couldn’t start that run. Check the server log, then try again."
        />
      )}

      <DashboardStatus
        report={report}
        runs={runs}
        privacy={privacy}
        schedule={schedule}
      />

      <PrivacyCallout status={privacy.data} />

      {report.data !== undefined && !firstRun && <GuideCard />}

      {loading ? (
        <ReportSkeleton />
      ) : firstRun ? (
        <FirstRunPanel
          people={enabled}
          nextRun={nextRowRun(schedule.data)?.at}
          pending={pending}
          onRun={start}
          runningId={inFlight?.id}
        />
      ) : (
        <ImpactReport />
      )}
    </div>
  );
}
