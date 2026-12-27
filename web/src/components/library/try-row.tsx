import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { ErrorState } from "@/components/query-boundary";
import { AgentInstructions } from "@/components/rows/agent/agent-instructions";
import { AgentPrompt } from "@/components/rows/agent/agent-prompt";
import { AgentTryIt } from "@/components/rows/agent/agent-try-it";
import { reachedUsers } from "@/components/rows/row-facts";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { MEDIA_OPTIONS } from "@/lib/library-media";
import { useUsers } from "@/lib/queries";
import { agentScopePatch, useAgentStatus } from "@/lib/rows/agent";
import { blankInput } from "@/lib/rows/collections";
import { findRowTemplate } from "@/lib/rows/row-templates";
import type { CollectionInput } from "@/lib/types";

const CARD = "min-w-0 rounded-xl border bg-card p-5 shadow-elevated";

/** A list from the AI without making a row: the AI agent template's values, plus what is changed here. */
export function TryRow() {
  const navigate = useNavigate();
  const status = useAgentStatus();
  const users = useUsers();
  // Only what was changed: it is also what the editor is handed by "Save as a row".
  const [patch, setPatch] = useState<Partial<CollectionInput>>({});
  const set = (next: Partial<CollectionInput>) => setPatch((current) => ({ ...current, ...next }));
  const input: CollectionInput = { ...blankInput(), ...findRowTemplate("ai-agent")?.values, ...patch };

  if (status.isPending) {
    return (
      <div role="status" aria-label="Loading the AI settings">
        <Skeleton className="h-96 w-full" />
      </div>
    );
  }
  if (status.data === undefined) return <ErrorState error={status.error} onRetry={() => void status.refetch()} />;
  if (!status.data.ai_ready) {
    return (
      <p className={`${CARD} text-sm`}>
        Add an AI provider first.{" "}
        <Link to="/settings#connection-llm" className="underline underline-offset-2 hover:text-foreground">
          Settings, Connections, AI provider
        </Link>
      </p>
    );
  }

  return (
    <div className="grid items-start gap-5 lg:grid-cols-2">
      <div className={`${CARD} space-y-6`}>
        <AgentPrompt input={input} set={set} collection={null} status={status.data} />
        <Segmented
          legend="Films or shows"
          value={input.media}
          onChange={(media) => set({ media })}
          options={MEDIA_OPTIONS}
        />
        <Segmented
          legend="Who it is for"
          value={input.agent_scope}
          onChange={(scope) => set(agentScopePatch(scope, input.agent_tools))}
          options={[
            { value: "everyone", label: "Everyone" },
            { value: "person", label: "One person" },
          ]}
        />
        <AgentInstructions input={input} />
      </div>
      <div className={CARD}>
        {users.isError && <ErrorState compact error={users.error} onRetry={() => void users.refetch()} />}
        <AgentTryIt
          input={input}
          collection={null}
          users={reachedUsers(input, users.data ?? [])}
          status={status.data}
          unread="Shortlist hasn’t read your libraries yet. Press Check now above."
          made={
            <Button
              type="button"
              onClick={() =>
                void navigate("/rows/new/full?template=ai-agent", {
                  state: {
                    ...patch,
                    agent_prompt: input.agent_prompt,
                    agent_scope: input.agent_scope,
                    media: input.media,
                    size: input.size,
                  },
                })
              }
            >
              Save as a row
            </Button>
          }
        />
      </div>
    </div>
  );
}
