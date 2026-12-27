import { Link } from "react-router";

import { ErrorState } from "@/components/query-boundary";
import { AgentChanges } from "@/components/rows/agent/agent-changes";
import { AgentSettings } from "@/components/rows/agent/agent-settings";
import { AgentTryIt } from "@/components/rows/agent/agent-try-it";
import { UsageAndPause } from "@/components/rows/ai/ai-row-section";
import type { ReportUnfinished } from "@/components/rows/ai/use-report-unfinished";
import { reachedUsers } from "@/components/rows/row-facts";
import { Skeleton } from "@/components/ui/skeleton";
import { aiAccess, useAgentStatus } from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import type { Collection, CollectionInput, Settings, User } from "@/lib/types";

const CARD = "min-w-0 scroll-mt-32 rounded-xl border bg-card p-5 shadow-elevated md:scroll-mt-20";
const LINK = "underline underline-offset-2 hover:text-foreground";

/** An AI agent row's own part of the editor (#291): what to do, a try, and changes. */
export function AgentSection({
  input,
  set,
  collection,
  users,
  settings,
  unsaved,
  onScope,
  onUnfinished,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  users: User[];
  settings: Settings | undefined;
  unsaved: boolean;
  onScope: (scope: CollectionInput["agent_scope"]) => void;
  onUnfinished: ReportUnfinished;
}) {
  const status = useAgentStatus();
  const audience = reachedUsers(input, users);
  // A ChatGPT plan only makes a list everyone shares.
  const needsKey = status.data !== undefined && aiAccess(status.data) === "plan" && input.agent_scope === "person";

  return (
    <section id="ai" aria-labelledby="ai-heading" className="scroll-mt-32 space-y-3 md:scroll-mt-20">
      <h2 id="ai-heading" tabIndex={-1} className="text-base font-semibold focus:outline-none">
        AI row
      </h2>
      {status.isPending ? (
        <div role="status" aria-label="Loading the AI row settings" className="grid gap-5 lg:grid-cols-2">
          <Skeleton className="h-96 w-full" />
          <Skeleton className="h-96 w-full" />
        </div>
      ) : status.isError ? (
        <ErrorState error={status.error} onRetry={() => void status.refetch()} />
      ) : (
        <div className="space-y-5">
          {aiAccess(status.data) === "none" && (
            <p role="alert" className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm">
              This row needs an AI provider.{" "}
              <Link to={CONNECTIONS_SETTINGS} className={LINK}>
                Add one in Settings
              </Link>
              .
            </p>
          )}
          {!status.data.library_indexed && (
            <p className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm">
              Shortlist hasn’t read your libraries yet.{" "}
              <Link to="/library" className={LINK}>
                Read them on the Library page
              </Link>
              .
            </p>
          )}
          <div className="grid items-start gap-5 lg:grid-cols-2">
            <div className={CARD}>
              <AgentSettings
                input={input}
                set={set}
                collection={collection}
                status={status.data}
                settings={settings}
                reach={audience.length}
                onScope={onScope}
              />
            </div>
            <section id="try-it" aria-label="Try it" className={CARD}>
              <AgentTryIt input={input} collection={collection} users={audience} status={status.data} />
            </section>
          </div>
          <div className={CARD}>
            <AgentChanges
              collection={collection}
              unsaved={unsaved}
              needsKey={needsKey}
              onUnfinished={onUnfinished}
            />
            <UsageAndPause collection={collection} tokensSpent={0} />
          </div>
        </div>
      )}
    </section>
  );
}
