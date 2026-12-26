import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import { formatDate, timeAgo } from "@/lib/format";
import { isInFlight } from "@/lib/jobs/job-activity";
import { fieldRows } from "@/lib/jobs/job-fields";
import { jobDuration, jobStatusLabel, jobStatusTone } from "@/lib/jobs/job-status";
import type { Job } from "@/lib/types";
import { cn } from "@/lib/utils";

/** What it was asked to do, what came back, and why it failed — so a failure is diagnosable here
 *  rather than in the container log. */
export function JobDetail({ job }: { job: Job }) {
  const rows: [string, string][] = [
    ...fieldRows(job.payload).map(([label, value]): [string, string] => [
      `Asked: ${label.toLowerCase()}`,
      value,
    ]),
    ...fieldRows(job.result, { skipHidden: true }),
  ];
  // A job back in `queued` after a failure still carries the timestamps of the attempt BEFORE this
  // one — the server never clears them, because `finished_at` is also the backoff clock. Labelling
  // those "Started"/"Took" would date work that has not begun, so say which attempt they describe.
  const retrying = job.status === "queued" && job.attempts > 0;
  if (job.started_at) {
    rows.push([
      retrying ? "Last attempt" : "Started",
      formatDate(job.started_at),
    ]);
  }
  const took = jobDuration(job);
  if (took) rows.push(["Took", took]);
  rows.push(["Attempts", `${job.attempts} of ${job.max_attempts}`]);

  return (
    <div className="space-y-2 border-t bg-muted/20 px-4 py-3 text-sm">
      {job.error && (
        <p className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-destructive-text">
          {job.error}
        </p>
      )}
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {rows.map(([label, value], index) => (
          <div key={`${label}-${index}`} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="break-words text-xs">{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/**
 * One job run as an expandable line, for the activity feed and for one kind's history.
 *
 * `label` names the job where the list mixes kinds. With it the line carries an extra column, so its
 * status drops to a second line on a phone and its detail and duration wait for a wider screen.
 */
export function JobOutcomeRow({ job, label, first }: { job: Job; label?: string; first: boolean }) {
  const [open, setOpen] = useState(false);
  const labelled = label !== undefined;
  const done = job.status === "done";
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
          <TriangleAlert aria-hidden="true" className="size-4 shrink-0 text-destructive-text" />
        )}
        {job.status === "running" && (
          <span aria-hidden="true" className="size-2 shrink-0 animate-pulse rounded-full bg-primary" />
        )}
        {/* Which JOB this was, in the same words as the Jobs tab — the raw kind (`sync.check`) means
            nothing to someone reading their own server's history. */}
        {labelled && <span className="min-w-0 flex-1 font-medium sm:w-36 sm:flex-none lg:w-48">{label}</span>}
        {/* w-44, not w-32: the longest status ("Failed after 3 attempts", 146px) was clipped to
            "Failed after 3 atte…" at EVERY width — the one column here whose text must survive. */}
        <span
          className={cn(
            labelled ? "order-1 w-full pl-7 sm:order-none sm:w-44 sm:shrink-0 sm:pl-0" : "w-40 shrink-0 truncate",
            jobStatusTone(job.status),
            done && "max-sm:sr-only",
          )}
          data-testid={labelled ? undefined : "history-status"}
        >
          {/* A success says nothing on screen; the column stays so the lines still line up. */}
          {done ? <span className="sr-only">Done</span> : jobStatusLabel(job)}
        </span>
        {/* In the feed, detail and duration only from `lg`: below it, five columns plus a 240px nav rail
            leave the detail ~30px, which truncates to nothing while pushing the row past the viewport. */}
        <span className={cn("min-w-0 flex-1 truncate text-muted-foreground", labelled && "hidden lg:block")}>
          {job.detail || job.error}
        </span>
        {jobDuration(job) && (
          <span
            className={cn(
              "hidden shrink-0 tabular-nums text-muted-foreground",
              labelled ? "ml-auto lg:ml-0 lg:block" : "sm:block",
            )}
          >
            {jobDuration(job)}
          </span>
        )}
        {/* `ml-auto` keeps the time hard right on the narrow layout, where the flex-1 detail that
            normally does the pushing is hidden. */}
        <span className={cn("shrink-0 whitespace-nowrap text-muted-foreground", labelled && "ml-auto lg:ml-0")}>
          {job.created_at ? timeAgo(job.created_at) : "—"}
        </span>
      </button>
      {open && <JobDetail job={job} />}
    </div>
  );
}

/** How many past runs one page of a job's history holds. */
const HISTORY_PAGE = 50;

/**
 * Every previous run of ONE job kind.
 *
 * Fetched per-kind and only once the operator opens it: a flat "last 25 jobs across all kinds" list
 * could not answer "has the roster sync been failing?" at all — a single noisy kind pushed every
 * other one off the end of it.
 */
export function JobHistory({ kind }: { kind: string }) {
  const jobs = useInfiniteQuery({
    queryKey: queryKeys.jobsOfKind(kind),
    queryFn: ({ pageParam }) =>
      pageParam === undefined
        ? api.getJobs(kind, HISTORY_PAGE)
        : api.getJobs(kind, HISTORY_PAGE, undefined, false, pageParam),
    initialPageParam: undefined as number | undefined,
    // A short page is the end of the history.
    getNextPageParam: (page) => (page.length < HISTORY_PAGE ? undefined : page.at(-1)?.id),
    refetchInterval: (query) =>
      (query.state.data?.pages.flat() ?? []).some(isInFlight) ? 3_000 : false,
  });

  if (jobs.isPending) return <Skeleton className="h-16 w-full" />;
  // A failed older page keeps the runs already listed; its message sits under them.
  if (jobs.isError && !jobs.isFetchNextPageError) {
    return (
      <p role="alert" className="px-1 py-2 text-sm text-destructive-text">
        Couldn&rsquo;t load this job&rsquo;s history.{" "}
        <button
          type="button"
          className="underline underline-offset-4"
          onClick={() => jobs.refetch()}
        >
          Try again
        </button>
      </p>
    );
  }
  const runs = jobs.data.pages.flat();
  if (runs.length === 0) {
    return (
      <p className="px-1 py-2 text-sm text-muted-foreground">
        This job hasn&rsquo;t run yet.
      </p>
    );
  }
  return (
    <div className="space-y-2">
      <div className="overflow-hidden rounded-md border">
        {runs.map((job, index) => (
          <JobOutcomeRow key={job.id} job={job} first={index === 0} />
        ))}
      </div>
      {jobs.isFetchNextPageError && (
        <MutationAlert error={jobs.error} fallback="Couldn’t load older runs." />
      )}
      {jobs.hasNextPage && (
        <div className="flex justify-center">
          <Button variant="outline" size="sm" loading={jobs.isFetchingNextPage} onClick={() => void jobs.fetchNextPage()}>
            Show older
          </Button>
        </div>
      )}
    </div>
  );
}
