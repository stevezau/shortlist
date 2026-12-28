import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { useReportUnfinished, type ReportUnfinished } from "@/components/rows/ai/use-report-unfinished";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDate, people } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import { AGENT_CHANGE_MAX, useAgentChanges, useAgentRuns, useMakeAgentList } from "@/lib/rows/agent";
import type { AgentRun, Collection } from "@/lib/types";

/** How many people's failures are spelled out. */
const FAILURES_SHOWN = 3;

/** Ask for something different, and make a new list now. Both act at once, apart from Save. */
export function AgentChanges({
  collection,
  unsaved,
  needsKey,
  onUnfinished,
}: {
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  /** The editor has changes a new list would not see. */
  unsaved: boolean;
  /** Only an API key can make this row's lists, and there is none. */
  needsKey: boolean;
  onUnfinished: ReportUnfinished;
}) {
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <h3 className="text-base font-semibold">Change something</h3>
        <p className="text-sm text-muted-foreground">
          Tell the AI in your own words. It remembers each change for later lists.
        </p>
      </div>
      {collection ? (
        <>
          <Changes collection={collection} onUnfinished={onUnfinished} />
          <MakeList collection={collection} unsaved={unsaved} needsKey={needsKey} />
        </>
      ) : (
        <p className="text-sm text-muted-foreground">Add the row first, then ask for changes here.</p>
      )}
    </div>
  );
}

function Changes({ collection, onUnfinished }: { collection: Collection; onUnfinished: ReportUnfinished }) {
  const id = useId();
  const [text, setText] = useState("");
  const { add, remove } = useAgentChanges(collection.id);
  useReportUnfinished(text !== "", onUnfinished);
  const send = () => {
    if (!text.trim()) return;
    add.mutate(text.trim(), { onSuccess: () => setText("") });
  };
  return (
    <div className="space-y-3">
      <div className="space-y-2">
        <Label htmlFor={id}>Ask for a change</Label>
        <div className="flex flex-wrap gap-2">
          <Input
            id={id}
            value={text}
            maxLength={AGENT_CHANGE_MAX}
            placeholder="Less horror, more from the 90s"
            className="min-w-0 flex-1 basis-48"
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter") return;
              event.preventDefault();
              send();
            }}
          />
          <Button type="button" variant="outline" onClick={send} loading={add.isPending} disabled={!text.trim()}>
            Change it
          </Button>
        </div>
      </div>
      {add.isError && <MutationAlert error={add.error} fallback="Couldn’t save that change. Try again." />}
      {remove.isError && <MutationAlert error={remove.error} fallback="Couldn’t remove that change. Try again." />}
      {collection.agent_changes.length === 0 ? (
        <p className="text-sm text-muted-foreground">No changes asked for yet.</p>
      ) : (
        <ul aria-label="Remembered changes" className="divide-y">
          {collection.agent_changes.map((change) => (
            <li key={change.added_at} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span className="min-w-0 [overflow-wrap:anywhere]">
                {change.text}{" "}
                <span className="whitespace-nowrap text-muted-foreground">
                  Added {formatDate(change.added_at, { dateOnly: true })}
                </span>
              </span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={`Remove: ${change.text}`}
                disabled={remove.isPending}
                onClick={() => remove.mutate(change.added_at)}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Each person's newest run that failed or hit a limit. The runs arrive newest first. */
function lastFailures(runs: AgentRun[]): AgentRun[] {
  const newest = new Map<number | null, AgentRun>();
  for (const run of runs) if (!newest.has(run.user_id)) newest.set(run.user_id, run);
  return [...newest.values()].filter((run) => run.status === "failed" || run.status === "capped");
}

function MakeList({ collection, unsaved, needsKey }: { collection: Collection; unsaved: boolean; needsKey: boolean }) {
  const queryClient = useQueryClient();
  const runs = useAgentRuns(collection.id);
  const make = useMakeAgentList(collection.id);
  const making = runs.data?.runs.filter((run) => run.status === "running").length ?? 0;
  const busy = make.isPending || making > 0;
  // A finished list renames the row and charges its tokens, so the rows are read again. Watched by which
  // runs have finished: a quick one can be over before it was ever seen running.
  const finished = runs.data?.runs.filter((run) => run.status !== "running").map((run) => run.id).join();
  const seen = useRef(finished);
  useEffect(() => {
    if (finished === undefined) return;
    if (seen.current !== undefined && seen.current !== finished) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
    }
    seen.current = finished;
  }, [finished, queryClient]);
  const failures = lastFailures(runs.data?.runs ?? []);
  const perPerson = collection.agent_scope === "person";
  const paused = collection.ai_paused;

  return (
    <div className="space-y-3 border-t pt-4">
      <Button
        type="button"
        variant="outline"
        onClick={() => make.mutate()}
        loading={busy}
        disabled={unsaved || needsKey || paused}
      >
        Make a new list now
      </Button>
      {paused && (
        <p className="text-sm text-muted-foreground">
          AI is paused for this row. Turn off Pause AI for this row to make a new list.
        </p>
      )}
      {unsaved && <p className="text-sm text-warning">Save your changes first to include them.</p>}
      <p role="status" className="text-sm text-muted-foreground empty:sr-only">
        {making > 0
          ? perPerson
            ? `Making lists for ${people(making)}. This can take a few minutes.`
            : "Making the list. This can take a few minutes."
          : ""}
      </p>
      {make.isError && <MutationAlert error={make.error} fallback="Couldn’t start a new list. Try again." />}
      {runs.isPending ? (
        <Skeleton className="h-5 w-2/3" role="status" aria-label="Loading past lists" />
      ) : runs.isError ? (
        <ErrorState compact error={runs.error} onRetry={() => void runs.refetch()} />
      ) : (
        failures.length > 0 && (
          <ul aria-label="Lists that failed" className="space-y-1 text-sm text-warning">
            {failures.slice(0, FAILURES_SHOWN).map((run) => (
              <li key={run.id}>
                {run.person ? `${run.person}: ` : ""}
                {run.error}
              </li>
            ))}
            {failures.length > FAILURES_SHOWN && <li>And {people(failures.length - FAILURES_SHOWN)} more.</li>}
          </ul>
        )
      )}
    </div>
  );
}
