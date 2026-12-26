import { useState } from "react";

import { DiscardDialog } from "@/components/rows/editor/discard-dialog";
import { AGENT_IDEAS, agentIdeaPatch, describeScopeChange, type AgentIdea } from "@/lib/rows/agent";
import type { AgentStatus, Collection, CollectionInput } from "@/lib/types";

/**
 * Ready requests, each filling the box above and the settings that suit it. It asks first when that would
 * replace words the owner typed, or change who a saved row's list is for.
 */
export function AgentIdeas({
  input,
  set,
  collection,
  status,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row; null while a new row is being added. */
  collection: Collection | null;
  status: AgentStatus;
}) {
  const [asked, setAsked] = useState<AgentIdea | null>(null);
  const prompt = input.agent_prompt.trim();
  const typed = prompt !== "" && !AGENT_IDEAS.some((idea) => idea.prompt === prompt);
  const dropsList = (idea: AgentIdea) =>
    collection !== null && idea.scope !== input.agent_scope && idea.scope !== collection.agent_scope;
  const use = (idea: AgentIdea) => set(agentIdeaPatch(idea, status));
  const scopeChange = asked && collection && dropsList(asked) ? describeScopeChange(collection, asked.scope) : null;

  return (
    <div className="space-y-1.5">
      <h3 className="text-sm font-medium">Starting ideas</h3>
      <ul aria-label="Starting ideas" className="grid gap-1.5 sm:grid-cols-2">
        {AGENT_IDEAS.filter((idea) => status.requests_on || !idea.askMissing).map((idea) => (
          <li key={idea.title} className="min-w-0">
            <button
              type="button"
              onClick={() => (typed || dropsList(idea) ? setAsked(idea) : use(idea))}
              className="h-full w-full rounded-md border border-border-strong bg-elevated px-3 py-2 text-left hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <span className="block text-sm font-medium">{idea.title}</span>
              <span className="block text-xs text-muted-foreground">{idea.line}</span>
            </button>
          </li>
        ))}
      </ul>
      <DiscardDialog
        open={asked !== null}
        title={`Use “${asked?.title ?? ""}”?`}
        description={[
          "It replaces your request and the settings that go with it.",
          ...(scopeChange ? [...scopeChange.lines, scopeChange.plexNote] : []),
        ].join(" ")}
        confirmLabel="Use this idea"
        onKeep={() => setAsked(null)}
        onConfirm={() => {
          if (asked) use(asked);
          setAsked(null);
        }}
      />
    </div>
  );
}
