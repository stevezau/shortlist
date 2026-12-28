import { Loader2 } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { AgentList, AgentSteps } from "@/components/rows/agent/agent-result";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDate, plural } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import { AGENT_PROMPT_MIN, runCost, useAgentRun, useAgentRuns, useTryAgentRow } from "@/lib/rows/agent";
import type { AgentRun, AgentStatus, Collection, CollectionInput, User } from "@/lib/types";

/** Why a list can't be tried now, or null. */
function blocked(
  input: CollectionInput,
  status: AgentStatus,
  person: User | undefined,
  unread: ReactNode,
  paused: boolean,
): ReactNode {
  if (paused) return "AI is paused for this row. Turn off Pause AI for this row to try it.";
  if (!status.ai_ready) return "Add an AI provider in Settings first.";
  if (!status.library_indexed) return unread;
  if (input.agent_prompt.trim().length < AGENT_PROMPT_MIN) return "Say what the row should do first.";
  if (input.agent_scope === "person" && !person) return "No one to try it for yet.";
  if (input.min_year !== null && input.max_year !== null && input.min_year > input.max_year) {
    return "The first year can’t be later than the last year.";
  }
  return null;
}

/**
 * A list made from the form as it stands, saved nowhere. Until one is tried, a saved row shows the last
 * list it made.
 */
export function AgentTryIt({
  input,
  collection,
  users,
  status,
  unread = (
    <>
      Shortlist hasn’t read your libraries yet.{" "}
      <Link to="/library" className="underline underline-offset-2 hover:text-foreground">
        Read them on the Library page
      </Link>
      .
    </>
  ),
  made,
}: {
  input: CollectionInput;
  collection: Collection | null;
  /** The people the row is for. */
  users: User[];
  status: AgentStatus;
  /** Why nothing can be tried before the libraries have been read. */
  unread?: ReactNode;
  /** What to offer under a list just made. */
  made?: ReactNode;
}) {
  const selectId = useId();
  const [personId, setPersonId] = useState<number | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const perPerson = input.agent_scope === "person";
  const person = perPerson ? (users.find((user) => user.id === personId) ?? users[0]) : undefined;
  const start = useTryAgentRow();
  const run = useAgentRun(runId);
  const running = start.isPending || (runId !== null && !run.isError && (!run.data || run.data.status === "running"));
  const tried = runId !== null && !running ? run.data : undefined;
  const reason = blocked(input, status, person, unread, collection?.ai_paused === true);

  const go = () => {
    setRunId(null);
    start.mutate(
      {
        ...(collection && { collection_id: collection.id }),
        prompt: input.agent_prompt.trim(),
        scope: input.agent_scope,
        tools: input.agent_tools,
        max_steps: input.agent_max_steps,
        max_tokens: input.agent_max_tokens,
        max_searches: input.agent_max_searches,
        history: input.agent_history,
        ask_missing: input.agent_ask_missing,
        watched_pct: input.watched_pct,
        media: input.media,
        library_keys: input.library_keys,
        user_id: person?.id ?? null,
        size: input.size,
        max_runtime: input.max_runtime,
        min_year: input.min_year,
        max_year: input.max_year,
      },
      { onSuccess: (started) => setRunId(started.run_id) },
    );
  };

  // One announcement when it starts and one when it ends, not one for every look-up.
  const announce = running
    ? "Trying it"
    : tried?.status === "ok"
      ? `Tried it: ${plural(tried.picks.length, "title")}`
      : "";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h3 className="text-base font-semibold">Try it</h3>
          <p className="text-sm text-muted-foreground">
            Nothing is written to Plex. It uses your AI provider, which may cost money.
          </p>
        </div>
        <Button type="button" variant="outline" onClick={go} loading={running} disabled={reason !== null}>
          {tried ? "Try again" : "Try it"}
        </Button>
      </div>
      {reason && <p className="text-sm text-warning">{reason}</p>}
      {perPerson && users.length > 0 && (
        <div className="space-y-2">
          <Label htmlFor={selectId}>Try it for</Label>
          <Select
            id={selectId}
            value={person?.id}
            onChange={(event) => {
              setPersonId(Number(event.target.value));
              setRunId(null);
              start.reset();
            }}
          >
            {users.map((user) => (
              <option key={user.id} value={user.id}>
                {personName(user)}
              </option>
            ))}
          </Select>
        </div>
      )}
      <p role="status" className="sr-only">
        {announce}
      </p>
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start it. Try again." />}
      {runId !== null && run.isError && <ErrorState error={run.error} onRetry={() => void run.refetch()} />}
      {running && <Working run={run.data} />}
      {tried ? (
        <Outcome run={tried} made={made} />
      ) : (
        !running &&
        !start.isError && (
          <LatestList collection={collection} userId={person?.id} perPerson={perPerson} />
        )
      )}
    </div>
  );
}

function Working({ run }: { run: AgentRun | undefined }) {
  return (
    <div className="space-y-2">
      <p className="flex items-start gap-3 text-sm text-muted-foreground">
        <Loader2 aria-hidden="true" className="mt-0.5 size-4 shrink-0 motion-safe:animate-spin" />
        Looking things up. This can take a few minutes. Keep this page open.
      </p>
      {run && run.steps.length > 0 && <AgentSteps steps={run.steps} />}
    </div>
  );
}

/** A finished run: the list, or the one sentence saying why there is none. */
function Outcome({ run, made }: { run: AgentRun; made: ReactNode }) {
  return (
    <div className="space-y-4">
      {run.status === "ok" ? (
        <AgentList run={run} />
      ) : (
        <>
          <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm">
            {run.error ?? "No list was made. Try again."}
          </p>
          {run.steps.length > 0 && (
            <div className="space-y-1">
              <h4 className="text-sm font-semibold">What it looked up</h4>
              <AgentSteps steps={run.steps} />
            </div>
          )}
        </>
      )}
      <p className="text-sm text-muted-foreground">{runCost(run)}</p>
      {run.status === "ok" && made}
    </div>
  );
}

/** The last list the saved row made, for one person on a row made for each. */
function LatestList({
  collection,
  userId,
  perPerson,
}: {
  collection: Collection | null;
  userId: number | undefined;
  perPerson: boolean;
}) {
  // A row whose scope was just switched has lists of the other kind, which saving drops.
  const same = collection !== null && (collection.agent_scope === "person") === perPerson;
  const runs = useAgentRuns(same ? collection.id : null, perPerson ? userId : undefined);
  const empty = (
    <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
      No list yet. Press Try it to see what this row would hold.
    </p>
  );
  if (!same) return empty;
  if (runs.isPending) {
    return (
      <div role="status" aria-label="Loading the last list" className="space-y-2">
        <Skeleton className="h-5 w-1/2" />
        <Skeleton className="h-36 w-full" />
      </div>
    );
  }
  if (runs.isError) return <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />;
  const latest = runs.data.runs.find((one) => one.status === "ok");
  if (!latest) return empty;
  return (
    <section aria-label="The latest list" className="space-y-3 border-t pt-4">
      <p className="text-sm text-muted-foreground">
        The latest list, made {formatDate(latest.finished_at ?? latest.started_at, { dateOnly: true })}.
      </p>
      <AgentList run={latest} />
      <p className="text-sm text-muted-foreground">{runCost(latest)}</p>
    </section>
  );
}
