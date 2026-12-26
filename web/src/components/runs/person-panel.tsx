import { Telescope } from "lucide-react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { PickList } from "@/components/pick-list";
import { FailureDetails } from "@/components/runs/failure-details";
import { PersonSteps } from "@/components/runs/person-steps";
import { RowPicks } from "@/components/runs/row-picks";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatDuration, plural, runStatusLabel, runStatusVariant } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import { missedRows, personRows } from "@/lib/runs/run-people";
import type { RunRowGroup } from "@/lib/runs/run-rows";
import { EXCLUSIONS_SKIPPED_NOTE } from "@/lib/runs/trace";
import type { RunDetail, RunLogEntry, RunUserResult } from "@/lib/types";

const NOTE = "max-w-2xl text-pretty text-sm text-muted-foreground";

/** "Took 30s, 7,788 AI tokens, 3 web searches", or "" when nothing was measured. */
function cost(result: RunUserResult): string {
  return [
    result.duration_ms ? `Took ${formatDuration(result.duration_ms)}` : "",
    result.llm_tokens ? `${result.llm_tokens.toLocaleString()} AI tokens` : "",
    result.exa_searches ? plural(result.exa_searches, "web search", "web searches") : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** What to say about a person with no titles to show. */
function emptyNote(run: RunDetail, result: RunUserResult, started: boolean, forNobody: boolean): string | null {
  if (result.status === "skipped")
    return result.reason ?? "No row was due for them. Check that a per-person row is on and includes them.";
  if (result.status === "cold_start" && result.reason) return result.reason;
  if (result.status !== "pending")
    return forNobody
      ? "Nothing was built for them in this run."
      : "No changes. This person’s rows were already up to date.";
  if (run.finished_at) return "The run stopped before it got to them.";
  return started ? null : "Waiting their turn. A few people are built at a time.";
}

/** One person in a run: what they got, or why they got nothing. */
export function PersonPanel({
  run,
  result,
  groups,
  liveLog,
  started,
  userId,
  row,
  onRow,
  library,
  onLibrary,
}: {
  run: RunDetail;
  result: RunUserResult;
  groups: RunRowGroup[];
  liveLog: RunLogEntry[];
  /** The run is still going and has reached this person. */
  started: boolean;
  /** Undefined when they are no longer on the Users page, so there is nothing to link to. */
  userId: number | undefined;
  /** The row and library on screen. Both outlive the person, so you can compare one row across people. */
  row: string | null;
  onRow: (slug: string) => void;
  library: string | null;
  onLibrary: (key: string) => void;
}) {
  const name = personName(result);
  const pending = result.status === "pending" && result.error === null;
  const rows = result.error === null ? personRows(result, groups, library) : [];
  const shownRow = rows.find((one) => one.slug === row) ?? rows[0];
  const entry = shownRow?.entries.find((one) => one.library_key === library) ?? shownRow?.entries[0];
  const missed = pending || result.error !== null ? null : missedRows(result, groups);
  const note = emptyNote(run, result, started, missed ? missed.decisions.size > 0 && !missed.decisions.has("due") : false);
  const spent = pending ? "" : cost(result);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-3">
        <div className="min-w-0 flex-1 basis-40 space-y-1">
          <h2 className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-lg font-semibold tracking-tight">
            {userId === undefined ? (
              <span className="min-w-0 break-words">{name}</span>
            ) : (
              <Link to={`/users/${userId}`} className="min-w-0 break-words rounded-sm underline-offset-4 hover:underline">
                {name}
              </Link>
            )}
            {!pending && result.status !== "ok" && (
              <Badge variant={runStatusVariant(result.status)}>{runStatusLabel(result.status)}</Badge>
            )}
          </h2>
          {entry && result.reason && <p className={NOTE}>{result.reason}</p>}
        </div>
        {result.has_trace && userId !== undefined && (
          <Button asChild variant="outline" size="sm" className="shrink-0">
            <Link to={`/runs/${run.id}/trace/${userId}`}>
              <Telescope aria-hidden="true" />
              How we picked
            </Link>
          </Button>
        )}
      </div>

      {result.error !== null ? (
        <FailureDetails run={run} failure={{ ...result, error: result.error }} kind="person" />
      ) : pending && started ? (
        <PersonSteps name={name} entries={liveLog.filter((line) => line.user === result.slug)} />
      ) : shownRow && entry ? (
        <>
          <div className="space-y-3">
            {rows.length > 1 ? (
              <Segmented
                ariaLabel="Row"
                value={shownRow.slug}
                onChange={onRow}
                options={rows.map((one) => ({
                  value: one.slug,
                  label: <span className="max-w-[15rem] truncate">{one.name}</span>,
                }))}
              />
            ) : (
              <h3 className="text-sm font-medium">{shownRow.name}</h3>
            )}
            {shownRow.entries.length > 1 && (
              <Segmented
                joined
                ariaLabel="Library"
                value={entry.library_key}
                onChange={onLibrary}
                options={shownRow.entries.map((one) => ({ value: one.library_key, label: one.library_title }))}
              />
            )}
            {result.exclusions_skipped?.includes(shownRow.slug) && <p className={NOTE}>{EXCLUSIONS_SKIPPED_NOTE}</p>}
          </div>
          <RowPicks key={`${result.slug}:${shownRow.slug}:${entry.library_key}`} entry={entry} />
        </>
      ) : result.picks.length > 0 ? (
        // A run recorded before results were kept per row has only the one list.
        <PickList picks={result.picks} collapseAfter={10} />
      ) : (
        note && <p className={NOTE}>{note}</p>
      )}

      {(missed?.text || spent) && (
        <div className="space-y-1 border-t pt-4 text-[13px] text-muted-foreground">
          {missed?.text && <p>{missed.text}</p>}
          {spent && <p className="tabular-nums">{spent}</p>}
        </div>
      )}
    </div>
  );
}
