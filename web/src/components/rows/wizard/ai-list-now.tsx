import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { PosterShelf } from "@/components/rows/wizard/poster-shelf";
import { Button } from "@/components/ui/button";
import { agentTryBody, useAgentTry } from "@/lib/rows/agent";
import { toInput } from "@/lib/rows/collections";
import type { Collection, User } from "@/lib/types";

/** An AI row's list made on request, because it costs AI tokens. Nothing is saved or written. */
export function AiListNow({ collection, person }: { collection: Collection; person: User | undefined }) {
  const { start, run, running, tried: done, runFailed, go } = useAgentTry();
  const userId = collection.agent_scope === "person" ? (person?.id ?? null) : null;

  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">The AI makes this list when the row is first built.</p>
      <Button variant="outline" size="sm" loading={running} onClick={() => go(agentTryBody(toInput(collection), collection.id, userId))}>
        Show me now
      </Button>
      {running && (
        <p role="status" className="text-sm text-muted-foreground">
          Looking things up. This can take a few minutes.
        </p>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start it. Try again." />}
      {runFailed && <ErrorState error={run.error} onRetry={() => void run.refetch()} />}
      {done && done.status !== "ok" && (
        <p role="alert" className="text-sm text-destructive-text">
          {done.error ?? "No list was made. Try again."}
        </p>
      )}
      {done?.status === "ok" && (
        <div className="space-y-2">
          <p role="status" className="text-sm font-medium [overflow-wrap:anywhere]">
            {done.name}
          </p>
          <PosterShelf picks={done.picks.map((pick) => ({ key: pick.tmdb_id, ratingKey: pick.rating_key, title: pick.title }))} />
        </div>
      )}
    </div>
  );
}
