import { useMutation, useQueryClient } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { describeCron } from "@/lib/cron";
import { plural } from "@/lib/format";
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

/** The page's title, what Shortlist holds of the libraries, and the button that reads them again. */
export function LibraryHeader() {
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
  const status = query.data;

  return (
    <div className="space-y-3">
      <PageHeader
        title="Library"
        className="mb-0"
        subtitle={status ? <Held status={status} /> : query.isPending && <Loading />}
        actions={
          status && (
            <Button
              type="button"
              variant="outline"
              loading={running}
              onClick={() => {
                setPressed({ since: status.checked_at, late: false });
                check.mutate(undefined, { onError: () => setPressed(null) });
              }}
            >
              Check now
            </Button>
          )
        }
      />
      {status ? (
        <Notices status={status} cron={schedule.data?.jobs.find((job) => job.kind === "library.index")?.cron ?? ""} />
      ) : (
        query.isError && <ErrorState compact error={query.error} onRetry={() => void query.refetch()} />
      )}
      <p role="status" className="sr-only">
        {running ? "Checking your libraries" : ""}
      </p>
      {check.isError && <MutationAlert error={check.error} fallback="Couldn’t start the check. Try again." />}
    </div>
  );
}

/** The size of the line it stands in for, so the page doesn't move when the counts arrive. */
function Loading() {
  return (
    <span className="inline-block h-3 w-64 max-w-full animate-pulse rounded-md bg-muted align-middle">
      <span className="sr-only">Loading your library</span>
    </span>
  );
}

function Held({ status }: { status: LibraryStatus }) {
  if (status.titles === 0) return "Shortlist hasn’t read your libraries yet.";
  const count = (value: number, one: string) => plural(value, one).replace(String(value), value.toLocaleString());
  const checked = status.checked_at ? dayAndTime(status.checked_at) : null;
  return (
    <>
      {count(status.films, "film")} and {count(status.titles - status.films, "show")}.
      {checked && ` Checked ${midSentence(checked.day)} at ${checked.time}.`}
    </>
  );
}

/** Only what the owner should know or do something about: a healthy library has no line here. */
function Notices({ status, cron }: { status: LibraryStatus; cron: string }) {
  if (status.titles === 0 && !status.problem) return null;
  const { ready, titles } = status;
  const unread = ready < titles && `${ready.toLocaleString()} of ${titles.toLocaleString()}`;
  return (
    <div className="max-w-3xl space-y-1 text-sm text-muted-foreground empty:hidden">
      {status.problem && (
        <p role="alert" className="flex gap-2 text-warning">
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          {status.problem}
        </p>
      )}
      {titles > 0 && !status.enabled && (
        <p>
          Search by description is off.{" "}
          <Link to="/settings#sources" className="underline underline-offset-2 hover:text-foreground">
            Turn it on
          </Link>
        </p>
      )}
      {/* The warning above says what is wrong, so pressing Check now would not help. */}
      {status.enabled && !status.problem && unread && (
        <p>
          {status.reading
            ? `Reading what they are about: ${unread} done.`
            : `${unread} ready to search by description. Press Check now to read the rest.`}
        </p>
      )}
      {titles > 0 && !status.live && (
        <p>Plex isn’t sending changes right now, so new titles are picked up by the check {howOften(cron)}.</p>
      )}
    </div>
  );
}
