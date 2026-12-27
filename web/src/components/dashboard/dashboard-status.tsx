import type { UseQueryResult } from "@tanstack/react-query";
import { Clock } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { StatusCell, StatusRow, StatusStrip } from "@/components/status-strip";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { describeCron } from "@/lib/cron";
import { runStatusLabel, sharedRows, timeAgo, timeUntil, plural } from "@/lib/format";
import { latestRunChain, nextRowRun } from "@/lib/dashboard-status";
import { cannotHide, exposureSentence, privacyGlance, rowsNotHidden } from "@/lib/privacy/privacy-attention";
import type {
  AccountPrivacy,
  EffectivenessReport,
  PrivacyStatus,
  Run,
  ScheduleResponse,
} from "@/lib/types";
import { dayTime } from "@/lib/when";

const linkClass =
  "rounded-sm underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function Pending() {
  return <Skeleton className="h-6 w-24" />;
}

function LastRunCell({
  report,
  runs,
}: {
  report: UseQueryResult<EffectivenessReport>;
  runs: UseQueryResult<Run[]>;
}) {
  const testId = "status-last-run";
  const chain = latestRunChain(runs.data);
  if (chain) {
    const run = chain.linkRun;
    const verdict = chain.health;
    // People and shared rows the run could not build for, named in the line under the verdict.
    const failed = chain.failed;
    const sharedFailed = chain.sharedFailed;
    return (
      <StatusCell
        testId={testId}
        label="Last run"
        // An OK run that failed somebody keeps its label but goes amber.
        tone={verdict.tone === "ok" && failed + sharedFailed > 0 ? "warn" : verdict.tone}
        value={
          verdict.warnings > 0 ? (
            <Badge variant="warning" className="border-warning/40">
              {verdict.label}
            </Badge>
          ) : (
            verdict.label
          )
        }
        sub={
          <>
            <Link to={`/runs/${run.id}`} className={linkClass}>
              {chain.finishedAt ? `${dayTime(chain.finishedAt)} (${timeAgo(chain.finishedAt)})` : `Run #${run.id}`}
            </Link>
            {/* A dry run wrote nothing, so its "OK" is not a claim about anyone's rows. */}
            {chain.dryRun && ", dry run"}
            {failed > 0 && `, ${failed} failed`}
            {sharedFailed > 0 && `, ${sharedRows(sharedFailed)} failed`}
          </>
        }
      />
    );
  }
  // The runs list holds only the newest few, so the last finished run can be older than all of them.
  // The report still knows its status, just not its privacy, so it says the status alone.
  const status = report.data?.runs.last_status;
  if (status) {
    const finished = report.data?.runs.last_finished ?? null;
    return (
      <StatusCell
        testId={testId}
        label="Last run"
        tone={status === "error" ? "error" : status === "ok" ? "ok" : "neutral"}
        value={runStatusLabel(status)}
        sub={finished ? `${dayTime(finished)} (${timeAgo(finished)})` : undefined}
      />
    );
  }
  // A list holding only unfinished runs proves nothing either way, so then the report decides.
  const neverRan = runs.data?.length === 0 || report.data !== undefined;
  const unanswered = runs.isPending || report.isPending ? <Pending /> : "Unknown";
  return <StatusCell testId={testId} label="Last run" tone="neutral" value={neverRan ? "None yet" : unanswered} />;
}

function NextRunCell({ schedule }: { schedule: UseQueryResult<ScheduleResponse> }) {
  const testId = "status-next-run";
  if (schedule.isPending) {
    return <StatusCell testId={testId} icon={Clock} label="Next run" value={<Pending />} />;
  }
  if (schedule.isError) {
    return (
      <StatusCell testId={testId} icon={Clock} label="Next run" value="Unknown" />
    );
  }
  const next = nextRowRun(schedule.data);
  if (!next) {
    return <StatusCell testId={testId} icon={Clock} label="Next run" value="Not scheduled" />;
  }
  return (
    <StatusCell
      testId={testId}
      icon={Clock}
      label="Next run"
      value={dayTime(next.at)}
      sub={
        <Link to="/rows" className={linkClass}>
          {timeUntil(next.at)}, set on each row
        </Link>
      }
      title={describeCron(next.cron) || undefined}
    />
  );
}

/** "kid can see 3 rows that aren't theirs" — the account's own evidence, never a bare "not private".
 *  The same figure and words as the Users list and the Privacy page's "Hides X of Y rows". */
function exposedPhrase(account: AccountPrivacy, status: PrivacyStatus, notEnforced: boolean): string {
  const name = account.display_name || account.user;
  if (rowsNotHidden(account, status) > 0) return exposureSentence(name, account, status);
  if (notEnforced) return `Plex isn’t applying ${name}’s share filter`;
  return `${name} isn’t hiding every row`;
}

function PrivacyCell({ privacy }: { privacy: UseQueryResult<PrivacyStatus> }) {
  const testId = "status-privacy";
  // The callout under the strip says the fix once and links to it, so the cell states the fact in
  // plain text rather than repeating the link.
  const calloutShown = privacy.data !== undefined && !privacy.data.error && cannotHide(privacy.data).length > 0;
  const cell = (tone: "ok" | "warn" | "error" | "neutral", value: ReactNode, sub?: ReactNode) => (
    <StatusCell testId={testId} label="Privacy" tone={tone} value={value} sub={sub} />
  );
  const toPrivacy = (text: string) => (
    <Link to="/privacy" className={linkClass}>
      {text} →
    </Link>
  );
  if (privacy.isPending) return cell("neutral", <Pending />);
  if (privacy.isError) return cell("neutral", "Couldn’t check", toPrivacy("Open Privacy"));
  const glance = privacyGlance(privacy.data);
  // A privacy claim always carries its age: the reading is a snapshot from plex.tv.
  const checked = <span className="block">Checked {timeAgo(privacy.data.read_at)}</span>;
  const withAge = (note: ReactNode) => (
    <>
      {note}
      {checked}
    </>
  );
  switch (glance.kind) {
    case "unreadable":
      return cell("warn", "Couldn’t read plex.tv", toPrivacy("Open Privacy"));
    case "rows_unknown":
      return cell("neutral", "Not measured", "Couldn’t list the rows on Plex");
    case "nothing_to_hide": {
      // "Every row is hidden before it appears" is untrue of an account Plex refuses hide rules for,
      // the moment its first row lands — so that promise is made only when no such account exists.
      const stuck = cannotHide(privacy.data).length;
      if (stuck > 0) {
        const phrase = `${plural(stuck, "account")} can’t be hidden`;
        return cell("warn", "Nothing to hide yet", withAge(calloutShown ? phrase : toPrivacy(phrase)));
      }
      return cell("neutral", "Nothing to hide yet", checked);
    }
    case "no_accounts":
      return cell("neutral", "No one to hide from", checked);
    case "counted": {
      const first = glance.exposed[0];
      const enforcement = privacy.data.enforcement;
      const phrase = first
        ? exposedPhrase(
            first,
            privacy.data,
            Boolean(enforcement?.measured && (enforcement.not_enforced?.[first.user]?.length ?? 0) > 0),
          )
        : null;
      return cell(
        glance.hiding === glance.total ? "ok" : "warn",
        `${glance.hiding} of ${plural(glance.total, "account")} private`,
        phrase === null
          ? checked
          : withAge(calloutShown ? <span className="text-warning">{phrase}</span> : toPrivacy(phrase)),
      );
    }
  }
}

/** Whether Plex answered, judged from the privacy reading the strip already has — it needs plex.tv
 *  (the share filters) and the server (the rows), so a clean reading proves both were reachable
 *  without a request of its own. */
function PlexCell({ privacy }: { privacy: UseQueryResult<PrivacyStatus> }) {
  const testId = "status-plex";
  if (privacy.isPending) return <StatusCell testId={testId} label="Plex" tone="neutral" value={<Pending />} />;
  if (privacy.isError) {
    return <StatusCell testId={testId} label="Plex" tone="neutral" value="Unknown" />;
  }
  if (privacy.data.error) {
    return <StatusCell testId={testId} label="Plex" tone="error" value="plex.tv unreachable" />;
  }
  if (privacy.data.rows_error) {
    return <StatusCell testId={testId} label="Plex" tone="error" value="Server not answering" />;
  }
  return <StatusCell testId={testId} label="Plex" tone="ok" value="Connected" />;
}

/**
 * The four facts the dashboard opens on: did last night work, when is the next one, is every row
 * still private, is Plex there. Each one restates an endpoint's answer and adds no judgement.
 */
export function DashboardStatus({
  report,
  runs,
  privacy,
  schedule,
}: {
  report: UseQueryResult<EffectivenessReport>;
  runs: UseQueryResult<Run[]>;
  privacy: UseQueryResult<PrivacyStatus>;
  schedule: UseQueryResult<ScheduleResponse>;
}) {
  return (
    <StatusStrip label="Status">
      <StatusRow className="lg:grid-cols-4">
        <LastRunCell report={report} runs={runs} />
        <NextRunCell schedule={schedule} />
        <PrivacyCell privacy={privacy} />
        <PlexCell privacy={privacy} />
      </StatusRow>
    </StatusStrip>
  );
}
