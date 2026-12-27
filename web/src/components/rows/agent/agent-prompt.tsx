import { useId } from "react";

import { AgentIdeas } from "@/components/rows/agent/agent-ideas";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { AGENT_PROMPT_MAX, AGENT_PROMPT_MIN } from "@/lib/rows/agent";
import type { AgentStatus, Collection, CollectionInput } from "@/lib/types";

/** What the row should do, in the owner's words, with the ready-made ideas under the box. */
export function AgentPrompt({
  input,
  set,
  collection,
  status,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
  /** The saved row; null while there is none yet. */
  collection: Collection | null;
  status: AgentStatus;
}) {
  const id = useId();
  const short = input.agent_prompt.trim().length < AGENT_PROMPT_MIN;
  return (
    <div className="space-y-2">
      <Label htmlFor={`${id}-prompt`}>What should this row do?</Label>
      <Textarea
        id={`${id}-prompt`}
        rows={4}
        maxLength={AGENT_PROMPT_MAX}
        value={input.agent_prompt}
        aria-describedby={short ? `${id}-short` : undefined}
        onChange={(event) => set({ agent_prompt: event.target.value })}
      />
      {short && (
        <p id={`${id}-short`} className="text-sm text-warning">
          Say what the row should do, in at least {AGENT_PROMPT_MIN} characters.
        </p>
      )}
      <AgentIdeas input={input} set={set} collection={collection} status={status} />
    </div>
  );
}
