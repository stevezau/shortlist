import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { QueryBoundary } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { describeCron } from "@/lib/cron";
import { plural, timeAgo } from "@/lib/format";
import { queryKeys, useLibraryStatus, useSchedule } from "@/lib/queries";
import { agentKeys } from "@/lib/rows/agent";
import type { LibraryStatus } from "@/lib/types";
import { dayAndTime, midSentence } from "@/lib/when";

/** How often the status is asked about while the libraries are being read. */
const POLL_MS = 3000;
/** How long after a press the button stays busy when no reading is seen: the read may be queued behind a run. */
const START_MS = 30_000;
/** How often to ask after that, until the queued read has run. */
const QUEUED_POLL_MS = 15_000;

/** "every 6 hours", from the owner's own schedule; "on its schedule" when it can't be put in a few words. */
function howOften(cron: string): string {
  const words = describeCron(cron).replace(/, at .*$/, "");
  return words.startsWith("Every ") ? words.toLowerCase() : "on its schedule";
}

/** What Shortlist holds of the libraries, how current it is, and the button that reads them again. */
export function LibraryStatusLines() {
  // The last full check when the button was pressed: a different one means that read has ended.
  const [pressed, setPressed] = useState<{ since: string | null; late: boolean } | null>(null);
  const waiting = (status: LibraryStatus | undefined) => pressed !== null && status?.checked_at === pressed.since;
  const query = useLibraryStatus(true, (status) => {
    if (status?.reading) return POLL_MS;
    if (!waiting(status)) return false;
    return pressed?.late ? QUEUED_POLL_MS : POLL_MS;
  });
  const schedule = useSchedule();
  const check = useMutation({ mutationFn: () => api.runJob("library.index", {}, true) });
  const reading = query.data?.reading ?? false;
  const queued = waiting(query.data);

  useEffect(() => {
    if (!queued || reading) return;
    const timer = setTimeout(() => setPressed((current) => current && { ...current, late: true }), START_MS);
    return () => clearTimeout(timer);
  }, [queued, reading]);

  // A finished check changes what an AI row can use and what the search can be filtered by, both asked separately.
  const queryClient = useQueryClient();
  const checkedAt = query.data?.checked_at;
  const seen = useRef(checkedAt);
  useEffect(() => {
    if (seen.current !== undefined && seen.current !== checkedAt) {
      void queryClient.invalidateQueries({ queryKey: agentKeys.status });
      void queryClient.invalidateQueries({ queryKey: queryKeys.libraryFilterOptions });
    }
    seen.current = checkedAt;
  }, [checkedAt, queryClient]);

  const running = reading || (queued && !pressed?.late) || check.isPending;

  return (
    <div className="space-y-3">
      <QueryBoundary query={query} skeleton={<Skeleton className="h-24 w-full" />}>
        {(status) => (
          <div className="flex flex-col items-start gap-3 rounded-xl border bg-card p-4 shadow-elevated sm:flex-row sm:justify-between">
            <div className="min-w-0 space-y-1 text-sm">
              <Held status={status} />
              {status.problem && (
                <p role="alert" className="text-warning">
                  {status.problem}
                </p>
              )}
              {status.updated_at && (
                <p className="text-muted-foreground">Last change picked up {timeAgo(status.updated_at)}.</p>
              )}
              {status.checked_at && <Checked at={status.checked_at} />}
              {!status.live && status.titles > 0 && (
                <p className="text-muted-foreground">
                  Plex isn’t sending changes right now, so new titles are picked up by the check{" "}
                  {howOften(schedule.data?.jobs.find((job) => job.kind === "library.index")?.cron ?? "")}.
                </p>
              )}
            </div>
            <Button
              type="button"
              variant="outline"
              className="shrink-0"
              loading={running}
              onClick={() => {
                setPressed({ since: status.checked_at, late: false });
                check.mutate(undefined, { onError: () => setPressed(null) });
              }}
            >
              Check now
            </Button>
          </div>
        )}
      </QueryBoundary>
      <p role="status" className="sr-only">
        {running ? "Checking your libraries" : ""}
      </p>
      {check.isError && <MutationAlert error={check.error} fallback="Couldn’t start the check. Try again." />}
    </div>
  );
}

function Held({ status }: { status: LibraryStatus }) {
  if (status.titles === 0) return <p>Shortlist hasn’t read your libraries yet.</p>;
  const shows = status.titles - status.films;
  return (
    <>
      <p className="font-medium">
        {status.titles.toLocaleString()} {status.titles === 1 ? "title" : "titles"} read:{" "}
        {plural(status.films, "film").replace(String(status.films), status.films.toLocaleString())} and{" "}
        {plural(shows, "show").replace(String(shows), shows.toLocaleString())}.
      </p>
      {!status.enabled ? (
        <p>
          Search by description is off.{" "}
          <Link to="/settings#sources" className="underline underline-offset-2 hover:text-foreground">
            Turn it on
          </Link>
        </p>
      ) : // The warning below says what is wrong, so nothing here says all is well.
      status.problem ? null : status.ready >= status.titles ? (
        <p>All ready to search by description.</p>
      ) : status.reading ? (
        <p>
          Reading what they are about: {status.ready.toLocaleString()} of {status.titles.toLocaleString()} done.
        </p>
      ) : (
        <p>
          {status.ready.toLocaleString()} of {status.titles.toLocaleString()} ready to search by description. Press
          Check now to read the rest.
        </p>
      )}
    </>
  );
}

function Checked({ at }: { at: string }) {
  const when = dayAndTime(at);
  if (!when) return null;
  return (
    <p className="text-muted-foreground">
      Last full check {midSentence(when.day)} at {when.time}.
    </p>
  );
}
