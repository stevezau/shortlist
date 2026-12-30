import { Clock, Download, Layers, Sparkles, Search, Shuffle, Users, Image as ImageIcon } from "lucide-react";
import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

import { StatusCell, StatusRow, StatusStrip } from "@/components/status-strip";
import { Badge } from "@/components/ui/badge";
import { failedSummary, formatDuration, people, plural, runElapsedMs, runStatusLabel } from "@/lib/format";
import { sourceLabel } from "@/lib/runs/pick-provenance";
import { nameList, runPrivacyVerdict } from "@/lib/runs/run-privacy";
import { builtRowSlugs } from "@/lib/runs/run-rows";
import { tokenSteps } from "@/lib/runs/run-format";
import { runHealth } from "@/lib/runs/run-status";
import type { RunDetail } from "@/lib/types";
import { timeOfDay } from "@/lib/when";
import type { DisplayNameLookup } from "@/lib/people/user-names";

/** A finished run's summary: one strip of facts read at a glance, rather than one dense text line. */

/** What "0 requested" was arrived at from, when the owner can act on it; undefined when it needs no words.
 *
 * A bare zero reads identically whether nothing was wanted, the floors emptied the pool, or the
 * rating gate ran out of lookups before reaching anything good — and only the last is something the
 * owner can act on.
 */
function requestHint(s: RunDetail["stats"]): string | undefined {
  if ((s.titles_requested ?? 0) > 0) return undefined;
  // `waiting`, not `queued`: queued also holds titles already requested or already in the library,
  // which wait nowhere (the live server queued 32 a night with an empty inbox). Checked before the
  // floors: a run that put five titles in the inbox worked exactly as configured.
  const waiting = s.requests_waiting;
  if (waiting) return `${waiting} awaiting approval`;
  // ABSENT is not zero. A run recorded before the queued count existed cannot say whether titles are
  // waiting, so blaming the rating floor would assert something the data does not support.
  const queued = s.requests_queued;
  if (queued === undefined || queued > 0) return undefined;
  const wanted = s.requests_wanted;
  // A healthy run on a complete library also lands on pool === 0, so blaming the floors there would
  // report a fault where there is none. `wanted` is net of titles already sent or rejected.
  if (wanted === 0) return undefined;
  if (s.requests_ratings_unavailable) return "MDBList couldn't be reached";
  const pool = s.requests_pool ?? 0;
  if (pool === 0) return "nothing cleared the demand or year limits";
  const examined = s.requests_examined ?? 0;
  // Neither number is a count of TITLES once a run has several rows: both are sums of per-row
  // checks, so a title two rows want is counted twice, while `requests_wanted` above is distinct.
  // Printing "of 3000 wanted" beside "1000 wanted" made the two disagree on the same card.
  if (examined < pool) return `rated ${examined} of ${pool}, none good enough`;
  return `rated all ${pool}, none cleared the rating limit`;
}

/** The AI tokens tooltip: the in/out split and the per-step breakdown. */
function tokenTitle(
  tokens: number,
  output: number | undefined,
  byStep: Record<string, number> | undefined,
): string {
  const split =
    output != null && output <= tokens
      ? `${(tokens - output).toLocaleString()} in, ${output.toLocaleString()} out.`
      : "";
  const steps = tokenSteps(byStep);
  const stepsText = steps.length > 0 ? `${steps.join(", ")}.` : "";
  // A run recorded before the split was measured has only the total, so the title says what it counts.
  const what = split || stepsText ? "" : "Input plus output tokens.";
  return [what, split, stepsText].filter(Boolean).join(" ");
}

/** Facts as one line of sentences: "A. B. Details below". */
function sentences(parts: (string | null)[]): string {
  return parts.filter(Boolean).join(". ");
}

function percent(share: number): string {
  return `${Math.round(share * 100)}%`;
}

export function RunStatTiles({
  run,
  displayName,
  owner,
}: {
  run: RunDetail;
  displayName: DisplayNameLookup;
  /** The server owner's username, left out of the privacy count: Plex can hide nothing from them. */
  owner?: string;
}) {
  const s = run.stats;
  const elapsed = runElapsedMs(run.began_at, run.finished_at);
  const failed = s.users_error ?? 0;
  // Skipped is neither a success nor a failure — a run where everyone was skipped must not be
  // counted as a success above three rows badged "Skipped".
  const skipped = s.users_skipped ?? 0;
  const requested = s.titles_requested ?? 0;
  const tokens = s.llm_tokens ?? 0;
  const exa = s.exa_searches ?? 0;
  const exaCacheHits = s.exa_cache_hits ?? 0;
  // Shared rows belong to nobody, so the people counters cannot see them. Rows built is the honest
  // headline for what a run DID.
  const sharedRows = run.shared_rows ?? [];
  const sharedBuilt = sharedRows.filter((row) => row.status === "ok").length;
  const perPersonRows = builtRowSlugs(run.users);
  const rowsBuilt = perPersonRows.size + sharedBuilt;
  const rowsHint = [
    perPersonRows.size > 0 ? `${perPersonRows.size} per person` : "",
    sharedBuilt > 0 ? `${sharedBuilt} shared` : "",
  ]
    .filter(Boolean)
    .join(", ");
  // Absent on a run recorded before the figure existed, null when the run did not use the AI search.
  const webAll = run.web_share?.all ?? null;
  const webPicked = run.web_share?.picked ?? null;
  const failedSources = Object.entries(s.failed_sources ?? {})
    .map(([source, count]) => `${sourceLabel(source)} for ${people(count)}`)
    .join(", ");
  const showTokens = tokens > 0;
  const showExa = exa > 0 || exaCacheHits > 0;
  const postersMade = s.ai_posters_made ?? 0;
  const postersFailed = s.ai_posters_failed ?? 0;
  // Only a warning or a failure earns a dot in place of the icon: a green dot on every healthy
  // run is a light nobody reads.
  const peopleTone =
    failed > 0
      ? "error"
      : (skipped > 0 && sharedBuilt === 0) || (run.status === "error" && !s.shared_error)
        ? "warn"
        : undefined;
  return (
    <StatusStrip label="Run summary">
      {/* The answer to "how did it go", in the order it is asked: did it work, how long, for whom,
          is everything still private, what changed. The privacy column is the widest because its
          value is a sentence, not a number. */}
      <StatusRow className="lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1fr)_minmax(0,0.75fr)_minmax(0,1.65fr)_minmax(0,1.1fr)] lg:[&>*:last-child:nth-child(odd)]:col-span-1">
        <ResultCell run={run} />
        <StatusCell
          icon={Clock}
          label="Duration"
          value={elapsed != null ? formatDuration(elapsed) : "—"}
          sub={
            elapsed != null && run.began_at ? `Started ${timeOfDay(run.began_at)}` : undefined
          }
        />
        <StatusCell
          icon={Users}
          tone={peopleTone}
          label="People"
          value={s.users_ok ?? 0}
          sub={
            failed > 0
              ? `${failed} failed${skipped > 0 ? `, ${skipped} skipped` : ""}`
              : skipped > 0
                ? // Only a WARNING when the run built nothing at all. A shared-row run skips every
                  // person by design, and flagging that amber said "something went wrong" about the
                  // normal outcome of the thing the operator asked for.
                  sharedBuilt > 0
                  ? `${skipped} skipped, no per-person row was due`
                  : `${skipped} skipped`
                : // Everyone can succeed while the RUN fails (a refused share filter belongs to no
                  // person), so a failed run says so here. A healthy one needs no words.
                  // A failed shared row is no person's failure; the Result cell names it.
                  run.status === "error" && !s.shared_error
                  ? (s.users_ok ?? 0) > 0
                    ? "built, but not promoted"
                    : run.error
                      ? "none recorded"
                      : "nobody was built"
                  : undefined
          }
        />
        <PrivacyCell run={run} displayName={displayName} owner={owner} />
        <StatusCell
          icon={Shuffle}
          label="Title changes"
          value={`+${s.titles_added ?? 0} / −${s.titles_removed ?? 0}`}
        />
      </StatusRow>
      {/* What the run made and spent, as ONE quiet line under the strip rather than a second grid:
          a grid of two to four cells under five left a ragged row of half-empty tiles. */}
      <div className="flex flex-wrap gap-x-6 gap-y-1.5 border-t px-4 py-3 text-[13px] text-muted-foreground">
        <MetaFact
          icon={Layers}
          label="Rows built"
          value={rowsBuilt}
          // A failed or stopped run that built nothing did not find "nothing due" — it never got that far.
          hint={
            rowsHint ||
            (run.status === "error"
              ? run.error
                ? "none recorded"
                : "none were built"
              : run.status === "aborted"
                ? "stopped before any were built"
                : undefined)
          }
        />
        <MetaFact
          icon={Download}
          warn={Boolean(s.requests_warnings?.length)}
          label="Requested"
          value={requested}
          hint={
            s.requests_warnings?.length
              ? s.requests_warnings.join("; ")
              : requested === 0 && run.status === "aborted"
                ? "the run was stopped"
                : requestHint(s)
          }
        />
        {failedSources && <MetaFact warn label="Sources that failed:" value={failedSources} />}
        {s.ai_stopped && <MetaFact warn label="AI stopped:" value={s.ai_stopped} />}
        {webAll != null && (
          <MetaFact
            icon={Search}
            label="Titles from AI web search"
            value={percent(webAll)}
            hint={
              webPicked != null && percent(webPicked) !== percent(webAll)
                ? `Picked for You: ${percent(webPicked)}`
                : undefined
            }
          />
        )}
        {showTokens && (
          <MetaFact
            icon={Sparkles}
            label="AI tokens"
            value={tokens.toLocaleString()}
            title={tokenTitle(tokens, s.llm_output_tokens, s.llm_tokens_by_step)}
          />
        )}
        {(postersMade > 0 || postersFailed > 0) && (
          <MetaFact
            icon={ImageIcon}
            label="AI posters"
            value={postersMade.toLocaleString()}
            hint={postersFailed > 0 ? `${postersFailed.toLocaleString()} failed` : undefined}
            warn={postersFailed > 0}
            title="Images the AI provider drew this run. A poster already drawn is reused and not counted."
          />
        )}
        {showExa && (
          <MetaFact
            icon={Search}
            label="Web searches"
            value={exa}
            hint={exaCacheHits > 0 ? `${exaCacheHits.toLocaleString()} more from cache` : undefined}
            title="Lookups sent to the web-search service this run. Separate from AI tokens."
          />
        )}
      </div>
    </StatusStrip>
  );
}

/** One figure in the run's quiet second line: icon (or a warning dot), what it is, the number, why. */
function MetaFact({
  icon: Icon,
  label,
  value,
  hint,
  warn = false,
  title,
}: {
  icon?: LucideIcon;
  label: string;
  value: ReactNode;
  hint?: string;
  warn?: boolean;
  title?: string;
}) {
  return (
    <p className="min-w-0 [overflow-wrap:anywhere]" title={title}>
      {warn ? (
        <span className="mr-1.5 inline-block h-2 w-2 rounded-full bg-warning align-middle" aria-hidden="true" />
      ) : Icon ? (
        <Icon className="mr-1.5 inline h-3.5 w-3.5 align-[-2px]" aria-hidden="true" />
      ) : null}
      <span>{label}</span> <span className="font-semibold text-foreground tabular-nums">{value}</span>
      {hint ? <span>{` (${hint})`}</span> : null}
    </p>
  );
}

/**
 * Did the run work. "OK · N warnings" is not a status of its own — the server has none (five queries
 * filter on `ok`/`error`) — it is an OK run whose privacy measurement flagged somebody.
 */
function ResultCell({ run }: { run: RunDetail }) {
  const failed = failedSummary(run.stats);
  if (run.status === "ok") {
    const health = runHealth(run);
    const warned = health.warnings > 0;
    return (
      <StatusCell
        label="Result"
        tone={warned ? "warn" : "ok"}
        value={
          warned ? (
            <Badge variant="warning" className="border-warning/40">
              {health.label}
            </Badge>
          ) : (
            "OK"
          )
        }
        sub={failed || undefined}
      />
    );
  }
  if (run.status === "error") {
    return (
      <StatusCell
        label="Result"
        tone="error"
        value="Failed"
        sub={
          run.promotion_blockers.length > 0
            ? "Nothing was promoted"
            : failed || "Didn’t finish cleanly"
        }
      />
    );
  }
  return <StatusCell label="Result" tone="neutral" value={runStatusLabel(run.status)} />;
}

function hidingLine(hiding: number, total: number): string {
  return `${hiding} of ${plural(total, "account")} ${total === 1 ? "hides" : "hide"} every row`;
}

/**
 * How many accounts hide every row that is not theirs, as far as THIS run can vouch for.
 *
 * Says "Not measured" rather than a count whenever the run did not look — an older run, a dry run, a
 * run that died before the merge — and "Not fully measured" when Plex's filter read did not run or the
 * run did not record who it could not vouch for. Accounts it could not vouch for are named under the
 * count. A count built on a check nobody ran is the all-clear this cell must never print.
 */
function PrivacyCell({ run, displayName, owner }: { run: RunDetail; displayName: DisplayNameLookup; owner?: string }) {
  const verdict = runPrivacyVerdict(
    run.privacy,
    run.users.map((user) => user.username).filter((name) => name !== owner),
  );
  // The callout under the strip names the account and carries the fix link, so the tile only points
  // at it: the same warning said three times (tile, link, callout) read as three problems.
  const flaggedLink = (flagged: string[]) => (flagged.length > 0 && run.privacy ? "Details below" : null);

  switch (verdict.kind) {
    case "not_measured":
      return (
        <StatusCell
          label="Privacy"
          tone="neutral"
          value="Not measured"
          sub={run.dry_run ? "Dry run: nothing to hide" : undefined}
        />
      );
    case "partly_measured":
      return (
        <StatusCell
          label="Privacy"
          tone={verdict.flagged.length > 0 ? "warn" : "neutral"}
          value="Not fully measured"
          // Privacy facts are never dropped for brevity: the reason the run couldn't measure stays beside the link.
          sub={sentences([
            run.privacy?.unreadable_filters === null
              ? "Plex’s share filters weren’t read on this run"
              : "Not every account was checked",
            flaggedLink(verdict.flagged),
          ])}
        />
      );
    case "no_accounts":
      return <StatusCell label="Privacy" tone="neutral" value="Nothing to check" />;
    case "counted":
      return (
        <StatusCell
          label="Privacy"
          tone={verdict.hiding === verdict.total ? "ok" : "warn"}
          value={hidingLine(verdict.hiding, verdict.total)}
          sub={
            flaggedLink(verdict.flagged) ??
            (verdict.enforcementChecked ? undefined : "Share filters saved; Plex’s enforcement wasn’t checked")
          }
        />
      );
    case "unvouched": {
      const names = (usernames: string[]) => nameList(usernames.map(displayName));
      const gaps = [
        ...(verdict.writeFailed.length > 0 ? [`Couldn’t save share filters for ${names(verdict.writeFailed)}`] : []),
        ...(verdict.unchecked.length > 0 ? [`Couldn’t check what ${names(verdict.unchecked)} can see`] : []),
        ...(verdict.leftAlone.length > 0 ? [`You left sharing alone for ${names(verdict.leftAlone)}`] : []),
      ];
      const link = flaggedLink(verdict.flagged);
      const faults = verdict.flagged.length + verdict.writeFailed.length + verdict.unchecked.length;
      return (
        <StatusCell
          label="Privacy"
          // Left alone is the owner's own choice, so on its own it is no warning — but never the green all-clear.
          tone={faults > 0 ? "warn" : "neutral"}
          value={hidingLine(verdict.hiding, verdict.total)}
          sub={sentences([...gaps, link])}
        />
      );
    }
  }
}
