import { AlertTriangle } from "lucide-react";

import { panelRowClass, ReportPanel } from "@/components/dashboard/report-panel";
import { Why } from "@/components/why";
import { cn } from "@/lib/utils";
import type { EffectivenessReport } from "@/lib/types";
import { people, plural } from "@/lib/format";

/** What is NOT working: a short list of problems the owner can act on. With none, the card is gone. */

/** Mirrors `SETTLING_HOURS` server-side (`report_service`), which owns the rule. */
const SETTLED_AFTER_HOURS = 24;

export const WHY_GAVE_UP = `Films only, counted after ${SETTLED_AFTER_HOURS}h with no further play. The count resets if they come back. Series are not counted.`;

/** Below this many picks, nobody watching one says too little about a row to call it dead. */
const DEAD_ROW_MIN_PICKS = 20;
/** The card is a short list to act on, so it names a few dead rows and counts the rest. */
const DEAD_ROWS_LISTED = 3;
/** A handful of unwatched requests is ordinary. */
const MIN_SENT_REQUESTS = 5;

type Problem = {
  key: string;
  text: React.ReactNode;
  /** What to do about it, when there is something. */
  hint?: string;
};

/** People who were given picks and watched none of them — the biggest silent failure there is. */
function idlePeople(coverage: EffectivenessReport["coverage"]): Problem | null {
  // Straight from the API. Deriving it as `users_with_picks - users_watched` subtracted two
  // differently-scoped populations — the second counts anyone who watched in the window, including
  // someone whose pick landed last month — so it could reach zero while people who got picks this
  // week had watched nothing, and the card would then claim everyone had watched something.
  const idle = coverage.users_idle;
  if (idle <= 0) return null;
  return {
    key: "idle",
    text: (
      <>
        <strong className="font-medium text-foreground">{idle}</strong> of the{" "}
        {people(coverage.users_with_picks)} who got picks watched none of them
      </>
    ),
    hint:
      idle > coverage.users_with_picks / 2
        ? "More than half. Usually the row is not where they look."
        : undefined,
  };
}

/** A row that delivered and landed nothing. One row in two libraries is one line, its picks summed. */
function deadRows(rows: EffectivenessReport["per_row"]): Problem[] {
  const bySlug = new Map<string, { name: string; delivered: number; watched: number }>();
  for (const r of rows) {
    if (r.deleted) continue;
    const merged = bySlug.get(r.slug) ?? { name: r.name, delivered: 0, watched: 0 };
    merged.delivered += r.delivered;
    merged.watched += r.watched;
    bySlug.set(r.slug, merged);
  }
  const dead = [...bySlug.entries()].filter(([, r]) => r.delivered >= DEAD_ROW_MIN_PICKS && r.watched === 0);
  const unlisted = dead.length - DEAD_ROWS_LISTED;
  const problems: Problem[] = dead
    .slice(0, DEAD_ROWS_LISTED)
    .map(([slug, r]) => ({
      key: `dead-${slug}`,
      text: (
        <>
          <strong className="font-medium text-foreground">{r.name}</strong>{" "}
          delivered {r.delivered} picks and none were watched
        </>
      ),
    }));
  if (unlisted > 0) {
    problems.push({
      key: "dead-unlisted",
      text: `${plural(unlisted, "more row has", "more rows have")} had no picks watched`,
    });
  }
  return problems;
}

/**
 * Requested titles that nobody then watched.
 *
 * Deliberately NOT a flag for "a row landed picks but finished none". A series only counts as
 * finished when every episode is watched, so a TV row sitting on zero finishes is the normal case
 * (21 of 158 credited show picks on a real server), and flagging it would fire every day on every
 * server — which is how a list like this stops being read.
 */
function unwatchedRequests(
  requests: EffectivenessReport["requests"],
): Problem | null {
  // Only titles sent long enough ago to have been watched: one sent this morning says nothing yet.
  if (requests.old_unwatched < MIN_SENT_REQUESTS || requests.watched_after_sent > 0) return null;
  return {
    key: "requests",
    text: (
      <>
        <strong className="font-medium text-foreground">{requests.old_unwatched}</strong>{" "}
        requested titles haven’t been watched
      </>
    ),
    hint: "Check that the titles arrived and the row picked them up.",
  };
}

/** What the panel has to say: the problems worth listing, and whether it is too early to judge. */
function findProblems(report: EffectivenessReport): { tooEarly: boolean; problems: Problem[] } {
  // A maturity gate. `landing.rate === null` is the server saying no pick has had its full N
  // days yet. Without it a five-minute-old install would show three amber warnings that nobody had
  // watched anything. The card says so itself when it holds them back (below).
  // `?.` because an older report — or a caller that builds `overall` by hand — may carry no
  // landing block at all. Absent is NOT the same as `null`: null is the server saying "too
  // early to judge", absent is no opinion, and only the first may suppress a warning.
  const tooEarly = report.overall.landing?.rate === null;
  const idle = tooEarly ? null : idlePeople(report.coverage);
  // Only when the line above covers EVERYONE. "3 of 3 people got picks and watched none"
  // followed by one line per row saying the same of each row is one fact stated three
  // ways. When only SOME people are idle, the per-row breakdown says which rows — which is
  // new information and the reason this list exists.
  const idleCoversEveryone =
    idle !== null &&
    report.coverage.users_idle === report.coverage.users_with_picks;
  const problems = [
    idle,
    ...(tooEarly || idleCoversEveryone
      ? []
      : deadRows(report.per_row)),
    unwatchedRequests(report.requests),
  ].filter((p): p is Problem => p !== null);
  return { tooEarly, problems };
}

export function NeedsALook({ report }: { report: EffectivenessReport }) {
  const { tooEarly, problems } = findProblems(report);
  // "Nothing to flag" is not a panel's worth of content: it stamped an all-clear card on every healthy
  // dashboard.
  if (problems.length === 0 && !tooEarly) return null;
  // The same size as every other panel's body text: a quieter note read as a footnote to a list that
  // was not there.
  const tooEarlyNote = tooEarly ? (
    <p className={cn("text-sm text-muted-foreground", panelRowClass, problems.length > 0 && "border-t")}>
      Too early to say who isn&rsquo;t watching: a pick gets{" "}
      {report.overall.landing?.matured_days ?? 30} days before it counts.
    </p>
  ) : null;
  return (
    <ReportPanel title="Worth a look" flush>
      {problems.length === 0 ? (
        tooEarlyNote
      ) : (
        <>
          <ul className="divide-y">
            {problems.map((problem) => (
              <li key={problem.key} className={cn("flex items-start gap-2.5", panelRowClass)}>
                <AlertTriangle
                  className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary/70"
                  aria-hidden="true"
                />
                <div className="min-w-0 text-sm text-muted-foreground">
                  <p className="leading-snug">
                    {problem.text}
                    {problem.hint && <Why text={problem.hint} />}
                  </p>
                </div>
              </li>
            ))}
          </ul>
          {tooEarlyNote}
        </>
      )}
    </ReportPanel>
  );
}
