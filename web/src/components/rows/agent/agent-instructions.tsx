import { useState } from "react";

import { ErrorState } from "@/components/query-boundary";
import { Skeleton } from "@/components/ui/skeleton";
import { useAgentInstructions } from "@/lib/rows/agent";
import type { CollectionInput } from "@/lib/types";

/** The words the AI works to, fetched when the owner opens them. */
export function AgentInstructions({ input }: { input: CollectionInput }) {
  const [open, setOpen] = useState(false);
  const query = useAgentInstructions(
    { scope: input.agent_scope, size: input.size, askMissing: input.agent_ask_missing },
    open,
  );
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        What the AI is told
      </summary>
      <div className="mt-2">
        {query.isError ? (
          <ErrorState compact error={query.error} onRetry={() => void query.refetch()} />
        ) : query.data ? (
          <p className="whitespace-pre-wrap rounded-md bg-elevated p-3 text-sm text-muted-foreground [overflow-wrap:anywhere]">
            {query.data.text}
          </p>
        ) : (
          <Skeleton className="h-24 w-full" role="status" aria-label="Loading what the AI is told" />
        )}
      </div>
    </details>
  );
}
