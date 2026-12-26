import { people } from "@/lib/format";
import { bannerListsPeople, failuresByReason, type FailureGroup } from "@/lib/runs/run-format";
import type { RunDetail } from "@/lib/types";

/** Says how many people, and whether it was one cause or several — the two facts that decide
 *  whether this is "one bad account" or "the server was down". */
function peopleFailedHeadline(groups: FailureGroup[]): string {
  const who = people(groups.reduce((n, g) => n + g.people.length, 0));
  return groups.length > 1
    ? `${who} didn’t get their rows, for ${groups.length} different reasons`
    : `${who} didn’t get their rows`;
}

/** Why a run failed for a reason that belongs to no single person — a share filter Plex refused, a
 *  sweep that could not run. The reason was always recorded, but lived only in `stats.error`, which
 *  nothing rendered: the page said "Failed" and left the operator reading container logs (issue #1). */
export function RunFailureBanner({ run }: { run: RunDetail }) {
  const blockers = run.promotion_blockers ?? [];
  // A run can be `error` with NOTHING at run level: the failure belonged to individual people.
  // Measured on a real server — run 4, `users_ok: 45, users_error: 1`, `stats.error` null and no
  // blockers — so this returned null and the page announced a failed run and then explained
  // nothing, leaving one bad account to be found by eye among forty-six.
  const perUser = failuresByReason(run.users);
  if (
    run.status !== "error" ||
    (!run.error && blockers.length === 0 && perUser.length === 0)
  )
    return null;
  return (
    <div
      role="alert"
      data-testid="run-failure"
      className="space-y-2 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm"
    >
      <p className="font-medium text-foreground">
        {blockers.length > 0
          ? "Nothing was promoted: Plex wouldn’t accept a share filter"
          : run.error
            ? "This run didn’t finish cleanly"
            : peopleFailedHeadline(perUser)}
      </p>
      {blockers.length > 0 && (
        <p className="text-muted-foreground">
          Plex refused the share filter for{" "}
          {blockers.length === 1
            ? "this account"
            : `${blockers.length} accounts`}
          , so rows were built but not put on the Home screen. This keeps one person’s row from showing to another.
        </p>
      )}
      {bannerListsPeople(run) ? (
        // Grouped by reason and NAMING the people, because the whole difficulty was finding them:
        // one failure among forty-five successes is invisible in a list of forty-six.
        perUser.map((group) => (
          <div key={group.raw} className="space-y-1">
            <p className="text-muted-foreground">
              {group.people.length === 1
                ? group.people[0]
                : `${group.people.length} people: ${group.people.join(", ")}`}
            </p>
            {group.known && <p className="text-foreground">{group.known}</p>}
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-background/60 p-2.5 font-mono text-xs text-destructive-text">
              {group.raw}
            </pre>
          </div>
        ))
      ) : (
        // `break-words`, not `break-all`: this is usually a sentence now (an unreachable Plex is
        // explained in words), and `break-all` splits those mid-word. A long URL still wraps.
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-background/60 p-2.5 font-mono text-xs text-destructive-text">
          {blockers.length > 0 ? blockers.join("\n") : run.error}
        </pre>
      )}
    </div>
  );
}

/** One problem that stopped several people, said once. Without it a server-wide outage looks like as many
 *  unrelated failures. */
export function CommonFailure({ run }: { run: RunDetail }) {
  // The banner above already names these people and their reason.
  if (bannerListsPeople(run)) return null;
  const top = failuresByReason(run.users).find((group) => group.known);
  if (!top || top.people.length < 2) return null;
  return (
    <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm">
      <p className="font-medium">{top.people.length} people failed with the same problem.</p>
      <p className="mt-1 text-muted-foreground">{top.known} The People tab has each full error.</p>
    </div>
  );
}
