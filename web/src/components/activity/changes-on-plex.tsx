import { Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";

import { useEventNames } from "@/components/activity/use-event-names";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { Segmented } from "@/components/fields/segmented";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  changeFailed,
  changeMode,
  changeRunId,
  describeChange,
  isNoOpChange,
  type ChangeDescription,
  type ChangeMode,
  type NameLookup,
} from "@/lib/describe-change";
import { clickedControl } from "@/lib/click-target";
import { triggerLabel, people, plural } from "@/lib/format";
import { useJobLabels } from "@/lib/jobs/job-activity";
import {
  usePlexChanges,
  useRuns,
  useSettings,
} from "@/lib/queries";
import type { AuditEvent, Run } from "@/lib/types";
import { clockTime, longDateTime } from "@/lib/when";

type ModeFilter = "all" | "real" | "dry";

interface ChangeLine {
  event: AuditEvent;
  description: ChangeDescription;
  mode: ChangeMode;
  failed: boolean;
}

/** Consecutive events that belong together: one run, one job's pass on one day, or edits made in the app. */
interface ChangeGroup {
  key: string;
  label: string;
  /** The job kind behind the group, named from the server's catalogue when the heading is drawn. */
  job?: string;
  facts: string[];
  /** The run behind the group wrote nothing. */
  dry?: boolean;
  lines: ChangeLine[];
  /** People whose row this run left exactly as it was — counted, not listed (see `isNoOpChange`). */
  unchanged: number;
}

function localDay(iso: string): string {
  const date = new Date(iso);
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function peopleIn(run: Run): number {
  return run.stats.users_ok + run.stats.users_error + (run.stats.users_skipped ?? 0);
}

function groupKey(event: AuditEvent): string {
  const runId = changeRunId(event);
  if (runId !== null) return `run:${runId}`;
  const job = typeof event.message.job === "string" ? event.message.job : "";
  return job ? `job:${job}:${localDay(event.ts)}` : `app:${localDay(event.ts)}`;
}

/** The header line's words for one group, from the run itself when the runs list still has it. */
function groupHeading(
  first: AuditEvent,
  events: AuditEvent[],
  runs: Map<number, Run>,
): Pick<ChangeGroup, "label" | "job" | "facts" | "dry"> {
  const runId = changeRunId(first);
  if (runId !== null) {
    const run = runs.get(runId);
    const dry = run ? run.dry_run : events.every((e) => e.message.dry_run === true);
    const facts = run
      ? [longDateTime(run.started_at), triggerLabel(run.trigger), people(peopleIn(run))]
      : [longDateTime(first.ts)];
    return { label: `Run #${runId}`, facts, dry };
  }
  const job = typeof first.message.job === "string" ? first.message.job : "";
  if (job) return { label: "Job", job, facts: [longDateTime(first.ts, false)] };
  return { label: "Outside a run", facts: [longDateTime(first.ts, false)] };
}

function groupChanges(events: AuditEvent[], runs: Map<number, Run>, names: NameLookup): ChangeGroup[] {
  const buckets: { key: string; events: AuditEvent[] }[] = [];
  for (const event of events) {
    const key = groupKey(event);
    const last = buckets[buckets.length - 1];
    if (last && last.key === key) last.events.push(event);
    else buckets.push({ key, events: [event] });
  }
  return buckets.map(({ key, events: bucket }, index) => {
    const first = bucket[0] as AuditEvent;
    const lines = bucket
      .filter((event) => !isNoOpChange(event))
      .map((event) => ({
        event,
        description: describeChange(event, names),
        mode: changeMode(event),
        failed: changeFailed(event),
      }));
    return {
      // The index keeps keys unique when one run's events are split by another writer's in between.
      key: `${key}:${index}`,
      ...groupHeading(first, bucket, runs),
      lines,
      unchanged: bucket.length - lines.length,
    };
  });
}

/** `change` wraps filter rules in backticks; they are set in the code face, ligatures off for `!=`. */
function ChangeText({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, i) =>
        i % 2 === 1 ? (
          <code
            key={i}
            className="font-mono text-[0.8125rem] text-accent-foreground [font-feature-settings:'liga'_0,'calt'_0] [font-variant-ligatures:none] [overflow-wrap:anywhere]"
          >
            {part}
          </code>
        ) : (
          <span key={i}>{part}</span>
        ),
      )}
    </>
  );
}

/** Said only when a change is not an ordinary real write. */
const MODE_NOTES: Record<ChangeMode, string> = {
  real: "",
  dry: "Dry run",
  setting: "Setting only, nothing written to Plex.",
  unrecorded: "Dry run not recorded.",
};

function RetentionNote({ months }: { months: number | undefined }) {
  if (months === undefined) return null;
  return (
    <p className="text-sm text-muted-foreground">
      {months > 0 ? `Kept for ${plural(months, "month")}.` : "Kept forever."}{" "}
      <Link to="/settings#advanced" className="underline underline-offset-4 hover:text-foreground">
        Change in Settings → System
      </Link>
    </p>
  );
}

/**
 * The Activity page's "Changes on Plex" tab: every write Shortlist made to Plex or plex.tv, real or
 * dry run, newest first — the audit trail plex-safety rule 10 keeps, finally with a screen.
 *
 * Grouped by the run that made each change (the run's own date, trigger and head count, when the runs
 * list still has it); a change made by a job or an edit in the app is grouped by day. The sentence comes
 * from `describeChange`; opening a line shows the event exactly as it was stored, so nothing is ever only
 * available as our paraphrase of it.
 */
export function ChangesOnPlex() {
  const changes = usePlexChanges();
  const runsQuery = useRuns();
  const settings = useSettings();
  const jobLabel = useJobLabels();
  const [search, setSearch] = useState("");
  const [mode, setMode] = useState<ModeFilter>("all");
  const [opened, setOpened] = useState<ChangeLine | null>(null);

  const names = useEventNames();
  const runs = useMemo(() => new Map((runsQuery.data ?? []).map((run) => [run.id, run])), [runsQuery.data]);
  const events = useMemo(() => changes.data?.pages.flat() ?? [], [changes.data]);
  const groups = useMemo(() => groupChanges(events, runs, names), [events, runs, names]);

  const needle = search.trim().toLocaleLowerCase();
  const filtering = needle !== "" || mode !== "all";
  const matches = (line: ChangeLine) =>
    (mode === "all" || line.mode === mode) &&
    (!needle ||
      `${line.description.who} ${line.description.what} ${line.description.change} ${line.event.scope}`
        .toLocaleLowerCase()
        .includes(needle));
  const shown = groups
    .map((group) => ({ ...group, lines: group.lines.filter(matches) }))
    .filter((group) => group.lines.length > 0 || (!filtering && group.unchanged > 0));
  const shownCount = shown.reduce((sum, group) => sum + group.lines.length, 0);
  const totalCount = groups.reduce((sum, group) => sum + group.lines.length, 0);
  const retention = settings.data?.["events.retention"];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex w-full flex-wrap items-center gap-3 sm:w-auto">
          <div className="relative w-full sm:w-72">
            <Search aria-hidden="true" className="absolute left-3 top-2.5 size-4 text-faint-foreground" />
            <Input
              type="search"
              aria-label="Filter changes"
              placeholder="Filter by person, row or account…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              className="pl-9"
            />
          </div>
          <Segmented<ModeFilter>
            ariaLabel="Show"
            value={mode}
            onChange={setMode}
            options={[
              { value: "all", label: "All" },
              { value: "real", label: "Real" },
              { value: "dry", label: "Dry run" },
            ]}
          />
        </div>
        <RetentionNote months={typeof retention === "number" ? retention : settings.data ? 0 : undefined} />
      </div>

      {changes.isPending ? (
        <Skeleton className="h-72 w-full" />
      ) : changes.isError && changes.data === undefined ? (
        <ErrorState error={changes.error} onRetry={() => void changes.refetch()} />
      ) : events.length === 0 ? (
        <EmptyState
          title="Nothing has changed on Plex yet"
          hint="Every write to Plex or plex.tv appears here, dry runs included."
        />
      ) : shown.length === 0 ? (
        <EmptyState
          title="No changes match"
          hint={`No match in the loaded changes.${changes.hasNextPage ? " Load older ones below." : ""}`}
          action={
            <Button
              variant="outline"
              onClick={() => {
                setSearch("");
                setMode("all");
              }}
            >
              Clear filters
            </Button>
          }
        />
      ) : (
        <div className="overflow-hidden rounded-xl border bg-card">
          <Table className="md:table-fixed">
            <TableHeader className="hidden md:table-header-group">
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-28 pl-4">Time</TableHead>
                <TableHead className="w-48 lg:w-64">Who / what</TableHead>
                <TableHead className="pr-4">Change</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody className="grid md:table-row-group">
              {shown.map((group) => {
                const facts = [...group.facts, ...(group.unchanged > 0 ? [`${group.unchanged} unchanged`] : [])];
                // A listed line carries its own "Dry run"; only a group with none says it in the heading.
                if (group.dry && group.lines.length === 0) facts.push("dry run, nothing written");
                return [
                  <TableRow key={group.key} className="block bg-muted/30 hover:bg-muted/30 md:table-row">
                    <TableCell colSpan={3} className="block px-4 py-2 text-sm text-muted-foreground md:table-cell">
                      <span className="mr-2 font-semibold text-foreground">
                        {group.job ? `${group.label}: ${jobLabel(group.job)}` : group.label}
                      </span>
                      {facts.join(", ")}
                    </TableCell>
                  </TableRow>,
                  ...group.lines.map((line) => (
                    <TableRow
                      key={line.event.id}
                      onClick={(event) => {
                        if (!clickedControl(event)) setOpened(line);
                      }}
                      className="grid cursor-pointer grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1 px-4 py-3 md:table-row md:p-0 [&>td]:p-0 md:[&>td]:px-3 md:[&>td]:py-3 md:[&>td]:align-top"
                    >
                      <TableCell className="col-start-2 row-start-1 whitespace-nowrap text-muted-foreground tabular-nums md:pl-4">
                        <time dateTime={line.event.ts}>{clockTime(line.event.ts)}</time>
                      </TableCell>
                      <TableCell className="col-start-1 row-start-1 min-w-0 [overflow-wrap:anywhere]">
                        <button
                          type="button"
                          onClick={() => setOpened(line)}
                          className="mr-2 rounded text-left font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:mr-0 md:block"
                        >
                          {line.description.who}
                          <span className="sr-only">, show the recorded change</span>
                        </button>
                        {line.description.what && (
                          <span className="text-sm text-muted-foreground md:block">{line.description.what}</span>
                        )}
                      </TableCell>
                      <TableCell className="col-span-2 row-start-2 min-w-0 [overflow-wrap:anywhere] md:pr-4">
                        <div className="flex items-start gap-3">
                          <div className="min-w-0 flex-1">
                            {line.failed && <span className="mr-1 font-medium text-destructive-text">Problem:</span>}
                            <ChangeText text={line.description.change} />
                          </div>
                          {MODE_NOTES[line.mode] && (
                            <span className="max-w-[40%] shrink-0 text-right text-muted-foreground">
                              {MODE_NOTES[line.mode]}
                            </span>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  )),
                ];
              })}
            </TableBody>
          </Table>
        </div>
      )}

      {/* A failed refresh or older page keeps what is already on screen, so it is reported beside it. */}
      {changes.isError && changes.data !== undefined && (
        <MutationAlert
          error={changes.error}
          fallback="Couldn’t load the changes. Check the server log if it keeps failing."
          onRetry={() => void (changes.isFetchNextPageError ? changes.fetchNextPage() : changes.refetch())}
        />
      )}

      {events.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-muted-foreground">
          <span role="status">
            Showing {shownCount} of {plural(totalCount, "change")}
            {changes.hasNextPage ? " loaded so far" : ""}
          </span>
          {changes.hasNextPage && (
            <Button
              variant="outline"
              size="sm"
              loading={changes.isFetchingNextPage}
              onClick={() => void changes.fetchNextPage()}
            >
              Load older changes
            </Button>
          )}
        </div>
      )}

      <Dialog open={opened !== null} onOpenChange={(open) => !open && setOpened(null)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Change #{opened?.event.id}</DialogTitle>
            <DialogDescription>
              {opened ? `${opened.event.scope}, ${longDateTime(opened.event.ts)}, as recorded` : ""}
            </DialogDescription>
          </DialogHeader>
          <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded-md border bg-muted/30 p-3 font-mono text-xs [font-variant-ligatures:none]">
            {opened ? JSON.stringify(opened.event.message, null, 2) : ""}
          </pre>
        </DialogContent>
      </Dialog>
    </div>
  );
}
