import { ErrorState } from "@/components/query-boundary";
import { AgentSteps } from "@/components/rows/agent/agent-result";
import { ReadableRowName } from "@/components/rows/readable-row-name";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDate } from "@/lib/format";
import { useAgentRuns } from "@/lib/rows/agent";
import type { Collection } from "@/lib/types";

/** What an agent row's latest list was made from, on the "How we picked" page. */
export function AgentLookups({ collection, userId }: { collection: Collection; userId?: number }) {
  const perPerson = collection.agent_scope === "person";
  const runs = useAgentRuns(collection.id, perPerson ? userId : undefined);
  const latest = runs.data?.runs.find((run) => run.status === "ok");
  return (
    <section
      aria-label="What the agent looked up"
      className="space-y-2 rounded-xl border bg-card p-5 shadow-elevated"
    >
      <h2 className="text-base font-semibold [overflow-wrap:anywhere]">
        What the agent looked up for <ReadableRowName row={collection} className="" />
      </h2>
      {runs.isPending ? (
        <Skeleton className="h-16 w-full" role="status" aria-label="Loading the look-ups" />
      ) : runs.isError ? (
        <ErrorState compact error={runs.error} onRetry={() => void runs.refetch()} />
      ) : latest ? (
        <>
          <p className="text-sm text-muted-foreground">
            For the list “{latest.name}”, made {formatDate(latest.finished_at ?? latest.started_at, { dateOnly: true })}.
          </p>
          <AgentSteps steps={latest.steps} />
        </>
      ) : (
        <p className="text-sm text-muted-foreground">No look-ups are kept for this row’s list.</p>
      )}
    </section>
  );
}
