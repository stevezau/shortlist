import {
  AlertCircle,
  Check,
  CircleDashed,
  CircleSlash,
  Clock3,
} from "lucide-react";
import { PersonStatusIcon } from "@/components/runs/person-status-icon";
import type { ReactNode } from "react";
import { Fragment, useState } from "react";

import { Segmented } from "@/components/fields/segmented";
import { Badge } from "@/components/ui/badge";
import { UserAvatar } from "@/components/user-avatar";
import { formatDuration } from "@/lib/format";
import { personStatus } from "@/lib/runs/run-stages";
import { personName } from "@/lib/people/user-names";
import { cn } from "@/lib/utils";
import type { RunLogEntry, RunRowCost, RunUserResult } from "@/lib/types";

/** A sticky section header inside the scrollable user list. */
function GroupLabel({ children }: { children: ReactNode }) {
  return (
    <p className="sticky top-0 z-10 bg-muted px-3 py-1.5 text-sm font-medium text-muted-foreground">
      {children}
    </p>
  );
}

const STATUS_CLASS = "inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground";

/** The right-hand status of a person's list row: failed, pending, skipped, not built, or done (with its time). */
function UserStatus({
  result,
  cost,
  built,
  running,
  live,
}: {
  result: RunUserResult;
  cost?: RunRowCost | null;
  built?: boolean | null;
  /** The run is still going, so an unfinished person is waiting or in progress, not just pending. */
  running: boolean;
  /** Their newest live-log line, once the run has reached them. */
  live?: RunLogEntry;
}) {
  if (result.error !== null) {
    return (
      <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-medium text-destructive-text">
        <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />
        Failed
      </span>
    );
  }
  if (result.status === "pending" && !running) {
    return (
      <span className={STATUS_CLASS}>
        Pending
        <CircleDashed className="h-3.5 w-3.5" aria-hidden="true" />
      </span>
    );
  }
  if (result.status === "pending") {
    if (!live) {
      return (
        <span className={STATUS_CLASS}>
          Waiting
          <Clock3 className="h-3.5 w-3.5" aria-hidden="true" />
        </span>
      );
    }
    const status = personStatus(live.stage, live.counts ?? {});
    return (
      <span className={cn(STATUS_CLASS, "min-w-0", status.phase === "writing" && "text-primary")}>
        <span className="truncate">{status.text}</span>
        <PersonStatusIcon phase={status.phase} />
      </span>
    );
  }
  if (result.status === "skipped") {
    return (
      <span className={STATUS_CLASS}>
        Skipped
        <CircleSlash className="h-3.5 w-3.5" aria-hidden="true" />
      </span>
    );
  }
  if (built === false) {
    // Nothing was written for them on THIS row — the run was cancelled before it got here, the
    // row was muted for them, or it produced no picks. A cost exists anyway: the row timer
    // starts before the cancel check, so a green tick beside "0s" would say "built instantly" about a
    // row that was never built at all.
    return (
      <span className={STATUS_CLASS}>
        Not built
        <CircleDashed className="h-3.5 w-3.5" aria-hidden="true" />
      </span>
    );
  }
  // This list is row-scoped — it lives inside ONE row's card — so the duration shown here is
  // THIS row's own time, not the person's whole-run total (`result.duration_ms`), which used
  // to repeat the same number beside every name regardless of which row was open.
  return (
    <span className={STATUS_CLASS}>
      {cost ? formatDuration(cost.duration_ms - cost.blocked_ms) : "Done"}
      <Check className="h-3.5 w-3.5 text-success" aria-hidden="true" />
    </span>
  );
}

/** One person as a full-width list row — far more scannable at 48 users than a wall of pills:
 *  name on the left, status/duration on the right, selected row highlighted. */
function UserRow({
  result,
  selected,
  onSelect,
  cost,
  built,
  added,
  notPrivate,
  running,
  live,
  panelId,
  tabStop,
}: {
  result: RunUserResult;
  selected: string;
  /** The panel the selected tab shows. */
  panelId: string;
  /** Whether Tab lands here. One person in the list does; the arrow keys reach the rest. */
  tabStop: boolean;
  onSelect: (slug: string) => void;
  running: boolean;
  live?: RunLogEntry;
  /** THIS row's own cost for this person. `null` on a legacy run that never measured it: "not
   *  recorded", not "0s", so it falls back to a plain "Done". */
  cost?: RunRowCost | null;
  /** Did this row deliver anything to them? `null`/`undefined` = not recorded, so say nothing. */
  built?: boolean | null;
  /** Titles THIS row added for them this run; nothing is said when it is zero or unknown. */
  added?: number;
  /** This run found their account can see rows that are not theirs. */
  notPrivate?: boolean;
}) {
  const failed = result.error !== null;
  const isSelected = result.slug === selected;
  return (
    <button
      type="button"
      role="tab"
      id={`${panelId}-${result.slug}`}
      aria-controls={panelId}
      aria-selected={isSelected}
      tabIndex={tabStop ? 0 : -1}
      onClick={() => onSelect(result.slug)}
      className={cn(
        "flex w-full items-center gap-3 border-l-2 px-3 py-2 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
        failed ? "border-l-destructive/70" : "border-l-transparent",
        isSelected ? "bg-raised shadow-selected-y" : "hover:bg-muted/60",
      )}
    >
      <UserAvatar name={personName(result)} size="sm" />
      <span className="min-w-0 flex-1">
        <span className="block break-words font-medium">
          {personName(result)}
        </span>
        {added !== undefined && added > 0 && (
          <span className="block text-xs text-muted-foreground tabular-nums">
            +{added} new
          </span>
        )}
      </span>
      {notPrivate && (
        <Badge variant="warning" className="shrink-0 border-warning/40 px-2 py-0">
          not private
        </Badge>
      )}
      <UserStatus result={result} cost={cost} built={built} running={running} live={live} />
    </button>
  );
}

/** The user nav at the top of a run. At 48 users a flat grid is a wall, so: a one-line summary,
 *  failures always up front, the (usually many) successes tucked behind a toggle, and a search box. */
export function UserTabs({
  results,
  selected,
  onSelect,
  panelId,
  costBySlug,
  builtBySlug,
  newBySlug,
  notPrivate,
  liveBySlug,
}: {
  results: RunUserResult[];
  selected: string;
  onSelect: (slug: string) => void;
  /** The id of the element showing the selected person. Each tab's id is `<panelId>-<slug>`. */
  panelId: string;
  /** THIS row's per-person cost, keyed by slug. */
  costBySlug: Map<string, RunRowCost | null>;
  /** Whether THIS row delivered anything to each person, keyed by slug. Separate from `costBySlug`
   *  because a cost exists for rows that were never written — see `RunRowPerson.built`. */
  builtBySlug: Map<string, boolean | null>;
  /** Titles THIS row added for each person, keyed by slug. */
  newBySlug: Map<string, number>;
  /** Lower-cased usernames the run's privacy measurement flagged. */
  notPrivate: Set<string>;
  /** While the run is going: each started person's newest live-log line, keyed by slug, so a pending
   *  person missing from it has not started. Undefined once the run has finished. */
  liveBySlug?: Map<string, RunLogEntry>;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"all" | "failed" | "ok">("all");
  const q = query.trim().toLowerCase();
  const failedTotal = results.filter((r) => r.error !== null).length;
  const pendingTotal = results.filter((r) => r.status === "pending").length;
  const skippedTotal = results.filter(
    (r) => r.error === null && r.status === "skipped",
  ).length;
  const okTotal = results.length - failedTotal - skippedTotal - pendingTotal;
  const isPending = (r: RunUserResult) => r.status === "pending";
  const isSkipped = (r: RunUserResult) =>
    r.error === null && r.status === "skipped";
  const isOk = (r: RunUserResult) =>
    r.error === null && !isSkipped(r) && !isPending(r);
  const mixed = failedTotal > 0 && okTotal + skippedTotal > 0; // a filter only helps when there's a mix
  const byStatus =
    !mixed || filter === "all"
      ? results
      : results.filter((r) =>
          filter === "failed" ? r.error !== null : !r.error,
        );
  const shown = q
    ? byStatus.filter(
        (r) =>
          r.username.toLowerCase().includes(q) ||
          (r.display_name ?? "").toLowerCase().includes(q),
      )
    : byStatus;
  const failed = shown.filter((r) => r.error !== null);
  const running = liveBySlug !== undefined;
  const inProgress = shown.filter((r) => isPending(r) && (liveBySlug?.has(r.slug) ?? false));
  // On a finished run nobody is waiting: its unfinished people keep the plain "Pending".
  const waiting = shown.filter((r) => isPending(r) && !inProgress.includes(r));
  const ok = shown.filter(isOk);
  const skipped = shown.filter(isSkipped);
  const many = results.length > 10;
  const bothGroups =
    [failed.length, ok.length, skipped.length, inProgress.length, waiting.length].filter(Boolean)
      .length > 1;
  // Unfinished groups always carry their label; the others only when more than one group is showing.
  const groups = [
    { label: "Failed", results: failed, labelled: bothGroups },
    { label: "In progress", results: inProgress, labelled: true },
    { label: "Succeeded", results: ok, labelled: bothGroups },
    { label: "Skipped", results: skipped, labelled: bothGroups },
    { label: running ? "Waiting" : "Pending", results: waiting, labelled: true },
  ];
  // A search or filter can hide the selected person; the list must still be reachable by keyboard.
  const tabStop = shown.some((r) => r.slug === selected)
    ? selected
    : groups.flatMap((group) => group.results)[0]?.slug;

  return (
    <div className="space-y-3">
      <div className="space-y-2">
        {mixed ? (
          <Segmented<"all" | "failed" | "ok">
            value={filter}
            onChange={setFilter}
            ariaLabel="Filter people by status"
            options={[
              { value: "all", label: `All ${results.length}` },
              { value: "failed", label: `Failed ${failedTotal}` },
              { value: "ok", label: `No errors ${results.length - failedTotal}` },
            ]}
          />
        ) : failedTotal > 0 ? (
          // Failures and skips explain the card header's "10 of 46 done", so they are said here.
          <p className="text-sm font-medium text-destructive-text">{failedTotal} failed</p>
        ) : pendingTotal === 0 && okTotal === 0 && skippedTotal > 0 ? (
          <p className="text-sm text-muted-foreground">{skippedTotal} skipped, nothing built</p>
        ) : null}
        {many && (
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Find a person…"
            className="h-8 w-full rounded-md border bg-background px-2.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-label="Search people in this run"
          />
        )}
      </div>

      {/* One scannable, scrollable list — failures first, so a partly-failed run opens on what you
          came for. A vertical list reads far better than a wrapped grid of 48 near-identical pills. */}
      <div>
        <div
          role="tablist"
          aria-label="People in this run"
          aria-orientation="vertical"
          className="max-h-96 divide-y divide-border/50 overflow-y-auto"
          onKeyDown={(event) => {
            const tabs = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
            const index = tabs.indexOf(event.target as HTMLButtonElement);
            if (index < 0) return;
            const next = event.key === "ArrowDown" ? (index + 1) % tabs.length : event.key === "ArrowUp" ? (index + tabs.length - 1) % tabs.length : event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : null;
            if (next === null) return;
            event.preventDefault();
            tabs[next]?.focus();
            tabs[next]?.click();
          }}
        >
          {groups.map(({ label, results: group, labelled }) => (
            <Fragment key={label}>
              {labelled && group.length > 0 && (
                <GroupLabel>
                  {label} · {group.length}
                </GroupLabel>
              )}
              {group.map((result) => (
                <UserRow
                  key={result.slug}
                  result={result}
                  selected={selected}
                  onSelect={onSelect}
                  panelId={panelId}
                  tabStop={result.slug === tabStop}
                  cost={costBySlug.get(result.slug)}
                  built={builtBySlug.get(result.slug)}
                  added={newBySlug.get(result.slug)}
                  notPrivate={notPrivate.has(result.username.toLowerCase())}
                  running={running}
                  live={liveBySlug?.get(result.slug)}
                />
              ))}
            </Fragment>
          ))}
          {shown.length === 0 && (
            <p className="px-3 py-8 text-center text-sm text-muted-foreground">
              No one matches “{query}”.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
