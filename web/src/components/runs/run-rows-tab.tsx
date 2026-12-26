import { AlertCircle, ChevronRight, Telescope } from "lucide-react";
import { useId, useState } from "react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { PickList } from "@/components/pick-list";
import { RowName } from "@/components/rows/row-name";
import { FailureDetails } from "@/components/runs/failure-details";
import { RowPicks } from "@/components/runs/row-picks";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { people, plural } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import { byName } from "@/lib/runs/run-people";
import {
  isFor,
  newTitles,
  rowCounts,
  rowSummary,
  withoutLibrary,
  type RowDecision,
  type RunRowGroup,
  type RunRowPerson,
  type RunRowsView,
} from "@/lib/runs/run-rows";
import type { RunDetail, RunSharedRowResult } from "@/lib/types";
import { cn } from "@/lib/utils";

const NOTE = "max-w-2xl text-pretty text-sm text-muted-foreground";

const LEFT_OUT: Partial<Record<RowDecision, (count: number) => string>> = {
  not_in_audience: (count) => `${people(count)} ${count === 1 ? "isn’t" : "aren’t"} in its audience.`,
  muted: (count) => `Muted for ${people(count)}.`,
  not_due: (count) => `Not due for ${people(count)}.`,
  out_of_season: (count) => `Out of season for ${people(count)}.`,
};

/** One person in a row's list, linking to this row on their own panel. */
function RowPersonLink({ person, slug, exposed }: { person: RunRowPerson; slug: string; exposed: boolean }) {
  const { result } = person;
  const added = newTitles(result.breakdown);
  const failed = result.error !== null;
  return (
    <Link
      to={{ search: new URLSearchParams({ tab: "people", user: result.slug, row: slug }).toString() }}
      className="flex min-h-9 items-center gap-2 rounded-md px-2 text-sm transition-colors hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <span className="min-w-0 flex-1 truncate">{personName(result)}</span>
      {exposed && <span className="shrink-0 text-xs font-medium text-warning">not private</span>}
      {failed ? (
        <span className="inline-flex shrink-0 items-center gap-1 text-[13px] text-destructive-text">
          <AlertCircle aria-hidden="true" className="size-3.5" />
          Failed
        </span>
      ) : result.breakdown.length === 0 ? (
        <span className="shrink-0 text-[13px] text-muted-foreground">Not built</span>
      ) : (
        added > 0 && <span className="shrink-0 text-[13px] text-muted-foreground tabular-nums">{added} new</span>
      )}
    </Link>
  );
}

/** Who a per-person row was built for, failures first, and how many people it leaves out. */
function RowPeople({ group, notPrivate }: { group: RunRowGroup; notPrivate: ReadonlySet<string> }) {
  const reached = group.people
    .filter((person) => isFor(person) && person.result.status !== "pending")
    .sort(
      (a, b) =>
        Number(b.result.error !== null) - Number(a.result.error !== null) || byName(a.result, b.result),
    );
  const leftOut = [...rowCounts(group).leftOut].map(([reason, count]) => LEFT_OUT[reason]?.(count));
  return (
    <div className="space-y-3">
      {reached.length > 0 ? (
        <ul className="-mx-2 grid gap-x-6 sm:grid-cols-2 xl:grid-cols-3">
          {reached.map((person) => (
            <li key={person.result.slug} className="min-w-0">
              <RowPersonLink
                person={person}
                slug={group.slug}
                exposed={notPrivate.has(person.result.username.toLowerCase())}
              />
            </li>
          ))}
        </ul>
      ) : (
        <p className={NOTE}>Nobody got this row.</p>
      )}
      {leftOut.length > 0 && <p className="text-[13px] text-muted-foreground">{leftOut.join(" ")}</p>}
    </div>
  );
}

/** A shared row's result: its titles in each library, or why it has none. */
function SharedRow({ run, shared }: { run: RunDetail; shared: RunSharedRowResult }) {
  const [library, setLibrary] = useState<string | null>(null);
  const entry = shared.breakdown.find((one) => one.library_key === library) ?? shared.breakdown[0];
  const duplicates = entry?.duplicates_removed?.length ?? 0;
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className={NOTE}>
          {shared.reason ?? "Built once for the whole server from what several people have watched, most watched first."}
        </p>
        {shared.has_trace && (
          <Button asChild variant="outline" size="sm" className="shrink-0">
            <Link to={`/runs/${run.id}/trace/row/${shared.collection_slug}`}>
              <Telescope aria-hidden="true" />
              How we picked
            </Link>
          </Button>
        )}
      </div>
      {shared.error && <FailureDetails run={run} failure={{ ...shared, slug: shared.collection_slug, error: shared.error }} kind="shared" />}
      {entry ? (
        <>
          {shared.breakdown.length > 1 && (
            <Segmented
              joined
              ariaLabel="Library"
              value={entry.library_key}
              onChange={setLibrary}
              options={shared.breakdown.map((one) => ({ value: one.library_key, label: one.library_title }))}
            />
          )}
          <RowPicks key={entry.library_key} entry={entry} />
          {duplicates > 0 && (
            <p className="text-[13px] text-muted-foreground">
              Removed {duplicates === 1 ? "a duplicate copy" : `${duplicates} duplicate copies`} of this row.
            </p>
          )}
        </>
      ) : shared.picks.length > 0 ? (
        <PickList picks={shared.picks} collapseAfter={10} />
      ) : (
        !shared.error && !shared.reason && <p className={NOTE}>This row got no titles.</p>
      )}
    </div>
  );
}

/** One row of the run on one line, opening to its people or, for a shared row, its titles. */
function RowLine({
  group,
  run,
  notPrivate,
  open,
  onToggle,
}: {
  group: RunRowGroup;
  run: RunDetail;
  notPrivate: ReadonlySet<string>;
  open: boolean;
  onToggle: () => void;
}) {
  const id = useId();
  const { shared } = group;
  const counts = rowCounts(group);
  const added = counts.added + newTitles(shared?.breakdown ?? []);
  const exposed = group.people.filter(
    (person) => isFor(person) && notPrivate.has(person.result.username.toLowerCase()),
  ).length;
  const failed = shared ? (shared.status === "error" ? "Failed" : "") : counts.failed > 0 ? `${counts.failed} failed` : "";
  // Nothing to open until the shared build, or someone the row is for, has reported.
  const ready = group.kind === "shared" ? shared !== null : run.finished_at !== null || counts.built + counts.failed > 0;
  const line = (
    <>
      <ChevronRight
        aria-hidden="true"
        className={cn(
          "mt-0.5 size-4 shrink-0 text-faint-foreground transition-transform motion-reduce:transition-none",
          open && "rotate-90",
          !ready && "invisible",
        )}
      />
      <span className="min-w-0 flex-1">
        <span className="block break-words">
          <RowName name={withoutLibrary(group.template)} plain />
        </span>
        <span className="mt-0.5 block text-[13px] text-muted-foreground">{rowSummary(group, !run.finished_at)}</span>
      </span>
      <span className="flex shrink-0 flex-col items-end gap-1 text-[13px] text-muted-foreground tabular-nums sm:flex-row sm:items-center sm:gap-3">
        {exposed > 0 && <span className="font-medium text-warning">{exposed} not private</span>}
        {failed && <Badge variant="destructive">{failed}</Badge>}
        {added > 0 && <span>{added.toLocaleString()} new</span>}
      </span>
    </>
  );
  return (
    <li>
      {ready ? (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={onToggle}
          className="flex w-full items-start gap-3 px-4 py-3.5 text-left text-sm transition-colors hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-5"
        >
          {line}
        </button>
      ) : (
        <div className="flex items-start gap-3 px-4 py-3.5 text-sm sm:px-5">{line}</div>
      )}
      {open && ready && (
        <div id={id} className="px-4 pb-5 pt-1 sm:pl-12 sm:pr-5">
          {shared ? <SharedRow run={run} shared={shared} /> : <RowPeople group={group} notPrivate={notPrivate} />}
        </div>
      )}
    </li>
  );
}

/** Why a run has no rows to list. */
function noRows(run: RunDetail, skipped: number): { title: string; hint: string } {
  if (!run.finished_at) return { title: "Getting ready…", hint: "Rows show here once the run starts." };
  if (run.error)
    return {
      title: "This run stopped before it built any rows",
      hint: "The error above says why. The Log tab has anything the run recorded before it stopped.",
    };
  if (run.status === "aborted")
    return {
      title: "This run was stopped before it built any rows",
      hint: "The Log tab has anything it recorded first.",
    };
  return {
    title: "This run built no rows",
    hint:
      skipped > 0
        ? `Nothing was due to run. ${plural(skipped, "row was", "rows were")} considered and skipped.`
        : run.users.length > 0
          ? "Older runs recorded results by person. See the People tab."
          : "The Log tab has what the run recorded.",
  };
}

/** What the run did, one line for each row it ran. */
export function RunRowsTab({
  run,
  view,
  open,
  onOpen,
  notPrivate,
}: {
  run: RunDetail;
  view: RunRowsView;
  /** The one row that is open. The page holds it, so Back from a person finds the row they were in still open. */
  open: string | null;
  onOpen: (slug: string | null) => void;
  /** Lower-cased usernames this run found could see rows that are not theirs. */
  notPrivate: ReadonlySet<string>;
}) {
  const { groups, notInRun } = view;
  if (groups.length === 0) {
    const { title, hint } = noRows(run, notInRun.length);
    return (
      <div className="rounded-xl border bg-card p-5 text-sm">
        <p className="font-medium">{title}</p>
        <p className="mt-1 text-muted-foreground">{hint}</p>
      </div>
    );
  }
  return (
    <div className="space-y-3">
      <ul className="divide-y overflow-hidden rounded-xl border bg-card">
        {groups.map((group) => (
          <RowLine
            key={group.slug}
            group={group}
            run={run}
            notPrivate={notPrivate}
            open={open === group.slug}
            onToggle={() => onOpen(open === group.slug ? null : group.slug)}
          />
        ))}
      </ul>
      {notInRun.length > 0 && (
        <p className="px-1 text-[13px] text-muted-foreground">
          Not in this run:{" "}
          {notInRun.map((row) => (row.outOfSeason ? `${row.title} (out of season)` : row.title)).join(", ")}
        </p>
      )}
    </div>
  );
}
