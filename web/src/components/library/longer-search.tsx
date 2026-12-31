import { ChevronRight } from "lucide-react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { AgentFailure, AgentList } from "@/components/rows/agent/agent-result";
import { AgentTimeline } from "@/components/rows/agent/agent-timeline";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { formatDuration, plural } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import type { LibraryPick } from "@/lib/library-pick";
import { personName } from "@/lib/people/user-names";
import { lookUps, runCost } from "@/lib/rows/agent";
import type { AgentRun, User } from "@/lib/types";

/** The longer AI search on the page: what it is doing, its answer, or why there is none. */
export function LongerSearch({
  pick,
  request,
  forPerson,
  users,
  onRetry,
  onMakeRow,
}: {
  pick: LibraryPick;
  request: string;
  forPerson: boolean;
  /** Undefined until they are read. */
  users: User[] | undefined;
  onRetry: () => void;
  /** Undefined while it can't be known what a row can use. */
  onMakeRow?: (answer: AgentRun) => void;
}) {
  const { run, running, answer, startError, readError } = pick;
  const lost = readError instanceof ApiError && readError.status === 404;
  // Named from the answer, not from who the page is set to.
  const madeFor = answer?.user_id ?? null;
  const person = users?.find((user) => user.id === madeFor);
  return (
    <>
      {running && <Working request={request} run={run} />}
      {startError && <MutationAlert error={startError} fallback="Couldn’t start it. Try again." onRetry={onRetry} />}
      {lost && (
        <p className="text-sm text-muted-foreground">
          That answer is no longer kept. Press {forPerson ? "Search" : "Look further"} to ask again.
        </p>
      )}
      {readError && !lost && <ErrorState error={readError} onRetry={pick.readAgain} />}
      {answer && (
        <Answer
          run={answer}
          heading={
            madeFor === null
              ? "Picked by your AI"
              : `Picked for ${person ? personName(person) : (answer.person ?? "someone")}`
          }
          // Someone turned off or gone can't have a row.
          onMakeRow={onMakeRow && (madeFor === null || person) ? () => onMakeRow(answer) : undefined}
        />
      )}
    </>
  );
}

/** What is searched for, how long it has taken, and each look-up as it happens. */
function Working({ request, run }: { request: string; run: AgentRun | undefined }) {
  const now = useLiveClock(true);
  const looked = lookUps(run?.steps ?? []).length;
  const ms = run ? Math.max(0, now - Date.parse(run.started_at)) : 0;
  return (
    <section className="space-y-5 rounded-xl border bg-card p-4 sm:p-5" aria-labelledby="ai-working">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 border-b pb-4">
        <h2 id="ai-working" className="sr-only">
          Looking for titles
        </h2>
        <p className="min-w-0 font-medium [overflow-wrap:anywhere]">{request}</p>
        <p className="shrink-0 text-sm tabular-nums text-muted-foreground">
          {formatDuration(ms, "words")}, {plural(looked, "look-up")}
        </p>
      </div>
      <AgentTimeline steps={run?.steps ?? []} working />
      <p className="text-sm text-muted-foreground">This can take a minute or two.</p>
    </section>
  );
}

/** The look-ups of a finished run and what it took, folded away under its list. */
function HowItGotHere({ run, open = false }: { run: AgentRun; open?: boolean }) {
  const looked = lookUps(run.steps).length;
  if (looked === 0) return null;
  return (
    <details open={open} className="group rounded-xl border bg-card">
      <summary className="flex cursor-pointer list-none items-center gap-3 rounded-xl p-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        <span className="font-medium">How it got here</span>
        <span className="text-muted-foreground">{plural(looked, "look-up")}</span>
      </summary>
      <div className="space-y-4 border-t p-4">
        <AgentTimeline steps={run.steps} />
        {run.status === "ok" && <p className="text-sm text-muted-foreground">{runCost(run)}</p>}
      </div>
    </details>
  );
}

function Answer({ run, heading, onMakeRow }: { run: AgentRun; heading: string; onMakeRow?: () => void }) {
  if (run.status === "ok") {
    return (
      <AgentList
        run={run}
        heading={heading}
        level={2}
        lookedUp={<HowItGotHere run={run} />}
        action={
          onMakeRow && (
            <div className="space-y-1 sm:text-right">
              <Button type="button" variant="outline" onClick={onMakeRow}>
                Make an AI row from this
              </Button>
              <p className="text-xs text-muted-foreground">An AI row asks again each week, so its titles change.</p>
            </div>
          )
        }
      />
    );
  }
  return (
    <AgentFailure
      run={run}
      level={2}
      // Open: with no list, what it tried is all there is to see.
      lookedUp={<HowItGotHere run={run} open />}
      message={
        run.status === "capped"
          ? "The AI looked at a lot and ran out of room before choosing. Ask for something narrower."
          : (run.error ?? "Nothing was picked. Try again.")
      }
    />
  );
}
