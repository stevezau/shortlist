import { useQuery } from "@tanstack/react-query";
import { ChevronRight, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { JobDetail } from "@/components/jobs/job-history";
import { QueryBoundary } from "@/components/query-boundary";
import { Segmented } from "@/components/segmented";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { isInFlight } from "@/lib/job-activity";
import { jobDuration, jobStatusLabel, jobStatusTone } from "@/lib/job-status";
import { queryKeys } from "@/lib/queries";
import type { Job, JobCatalogEntry } from "@/lib/types";

type Filter = "all" | "failed" | "active";

function ActivityRow({
  job,
  label,
  first,
}: {
  job: Job;
  label: string;
  first: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className={first ? "" : "border-t"}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2 text-left text-sm hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <ChevronRight
          aria-hidden="true"
          className={`size-4 shrink-0 text-muted-foreground transition-transform ${open ? "rotate-90" : ""}`}
        />
        {job.status === "failed" && (
          <TriangleAlert
            aria-hidden="true"
            className="size-4 shrink-0 text-destructive-text"
          />
        )}
        {job.status === "running" && (
          <span
            aria-hidden="true"
            className="size-2 shrink-0 animate-pulse rounded-full bg-primary"
          />
        )}
        {/* Which JOB this was, in the same words as the Jobs tab — the raw kind (`sync.check`) means
            nothing to someone reading their own server's history. */}
        <span className="min-w-0 flex-1 font-medium sm:w-36 sm:flex-none lg:w-48">
          {label}
        </span>
        {/* w-44, not w-32: the longest status ("Failed after 3 attempts", 146px) was clipped to
            "Failed after 3 atte…" at EVERY width — the one column here whose text must survive. */}
        <span className={`order-1 w-full pl-7 sm:order-none sm:w-44 sm:shrink-0 sm:pl-0 ${jobStatusTone(job.status)}`}>
          {jobStatusLabel(job)}
        </span>
        {/* Detail and duration only from `lg`: below it, five columns plus a 240px nav rail leave the
            detail ~30px, which truncates to nothing while pushing the row past the viewport. */}
        <span className="hidden min-w-0 flex-1 truncate text-muted-foreground lg:block">
          {job.detail || job.error || "—"}
        </span>
        {jobDuration(job) && (
          <span className="ml-auto hidden shrink-0 tabular-nums text-muted-foreground lg:ml-0 lg:block">
            {jobDuration(job)}
          </span>
        )}
        {/* `ml-auto` keeps the time hard right on the narrow layout, where the flex-1 detail that
            normally does the pushing is hidden. */}
        <span className="ml-auto shrink-0 whitespace-nowrap text-muted-foreground lg:ml-0">
          {job.created_at ? timeAgo(job.created_at) : "—"}
        </span>
      </button>
      {open && <JobDetail job={job} />}
    </div>
  );
}

/** Back-to-back finished runs of one job kind (a playback credit every few minutes) that would
 *  otherwise bury the nightly run, backups and syncs. Only `done` folds: a failure, a retry or a job
 *  in flight is something to look at one by one. */
function groupRepeats(rows: Job[]): Job[][] {
  const groups: Job[][] = [];
  for (const job of rows) {
    const previous = groups[groups.length - 1];
    if (job.status === "done" && previous?.[0]?.status === "done" && previous[0].kind === job.kind) {
      previous.push(job);
    } else {
      groups.push([job]);
    }
  }
  return groups;
}

function RepeatGroup({ jobs, label, first }: { jobs: Job[]; label: string; first: boolean }) {
  const [open, setOpen] = useState(false);
  const newest = jobs[0];
  return (
    <div className={first ? "" : "border-t"}>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2 text-left text-sm hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <ChevronRight
          aria-hidden="true"
          className={`size-4 shrink-0 text-muted-foreground transition-transform ${open ? "rotate-90" : ""}`}
        />
        <span className="min-w-0 flex-1 font-medium sm:w-36 sm:flex-none lg:w-48">{label}</span>
        <span className="shrink-0 rounded-full bg-muted px-2 text-xs tabular-nums text-muted-foreground">
          &times;{jobs.length}
        </span>
        <span className={`order-1 w-full pl-7 sm:order-none sm:w-auto sm:pl-0 ${jobStatusTone("done")}`}>
          All done
        </span>
        <span className="ml-auto shrink-0 whitespace-nowrap text-muted-foreground">
          {newest?.created_at ? `latest ${timeAgo(newest.created_at)}` : "—"}
        </span>
      </button>
      {open && (
        <div className="border-t bg-muted/20 pl-4">
          {jobs.map((job, index) => (
            <ActivityRow key={job.id} job={job} label={label} first={index === 0} />
          ))}
        </div>
      )}
    </div>
  );
}

/** How many job rows one page shows, and how many each "Show older" adds. */
const PAGE = 100;
/** The most `GET /api/system/jobs` returns; asking for more is refused outright. */
const MAX_JOBS = 200;

/**
 * Every job run on this server, newest first, whatever kind it was.
 *
 * The per-job histories answer "is the roster sync healthy?"; this answers the other question —
 * "what has my server actually been doing?" — which no amount of opening nine separate collapsibles
 * gets you. Both views exist because they are genuinely different questions.
 */
export function ActivityFeed({
  catalog,
  initialFilter = "all",
}: {
  catalog: JobCatalogEntry[];
  /** Where the "N failed" badge lands you. */
  initialFilter?: Filter;
}) {
  const [filter, setFilter] = useState<Filter>(initialFilter);
  // Every background job the server has ever run lands here, so the list only grows. A flat cap
  // silently hid everything past it — "every background job this server has run" was a promise the
  // view stopped keeping the moment you passed 100. Raise the ceiling on demand instead.
  const [limit, setLimit] = useState(PAGE);
  // `filter` is part of the KEY and of the request, not a predicate applied afterwards. Filtering
  // the fetched page client-side made the empty state lie: on a real server the eight failures sat
  // at job ids 587-596 while the newest hundred began at 680, so "Failed" rendered "No failed jobs.
  // Nothing has given up — that's the good outcome." underneath a badge reading "8 failed". A
  // confident wrong answer is worse than the dead end it replaced.
  const jobs = useQuery({
    queryKey: [...queryKeys.jobs, "activity", limit, filter],
    queryFn: () =>
      api.getJobs(undefined, limit, filter === "failed" ? "failed" : undefined),
    // Slow when idle rather than stopping: a feed of "every background job this server has run" that
    // never refetches shows a job appearing only if you happen to reload.
    refetchInterval: (query) =>
      (query.state.data ?? []).some(isInFlight) ? 3_000 : 15_000,
    // Keep the list on screen while the older jobs load. Not across filters, where the previous
    // rows would answer a different question.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey.at(-1) === filter ? previous : undefined,
  });
  // A full page back means there is probably more; a short one means we reached the end. The button
  // stays, spinning, while the older jobs are still on their way.
  const maybeMore = jobs.isPlaceholderData || (limit < MAX_JOBS && (jobs.data ?? []).length >= limit);

  const labels = Object.fromEntries(catalog.map((e) => [e.kind, e.label]));

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          Background jobs, newest first. Failed jobs retry automatically.
        </p>
        <Segmented<Filter>
          ariaLabel="Filter activity"
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "All" },
            { value: "active", label: "In flight" },
            { value: "failed", label: "Failed" },
          ]}
        />
      </div>

      <QueryBoundary
        query={jobs}
        skeleton={<Skeleton className="h-64 w-full" />}
      >
        {(rows) => {
          // "failed" arrives already narrowed by the server; only "active" is still a predicate,
          // because queued-or-running is two statuses and the endpoint takes one.
          const shown = filter === "active" ? rows.filter(isInFlight) : rows;
          if (rows.length === 0 && filter === "all") {
            // An empty state has to say WHY, or a working feature reads as a broken one.
            return (
              <p className="rounded-md border border-dashed bg-muted/30 p-4 text-sm text-muted-foreground">
                No jobs yet. They appear here after you disable someone, when a
                new person gets access to your server, or when you run one from
                the Jobs tab.
              </p>
            );
          }
          if (shown.length === 0) {
            return (
              <p className="rounded-md border border-dashed bg-muted/30 p-4 text-sm text-muted-foreground">
                No {filter === "active" ? "jobs in flight" : "failed jobs"}.
              </p>
            );
          }
          return (
            <>
              <div className="overflow-hidden rounded-md border">
                {groupRepeats(shown).map((group, index) => {
                  const lead = group[0] as Job;
                  const label = labels[lead.kind] ?? lead.kind;
                  return group.length > 1 ? (
                    <RepeatGroup key={lead.id} jobs={group} label={label} first={index === 0} />
                  ) : (
                    <ActivityRow key={lead.id} job={lead} label={label} first={index === 0} />
                  );
                })}
              </div>
              {maybeMore && (
                <div className="flex justify-center pt-1">
                  <Button
                    variant="outline"
                    size="sm"
                    loading={jobs.isFetching}
                    onClick={() => setLimit(Math.min(limit + PAGE, MAX_JOBS))}
                  >
                    Show older
                  </Button>
                </div>
              )}
            </>
          );
        }}
      </QueryBoundary>
    </div>
  );
}
