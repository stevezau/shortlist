import { useId } from "react";

import { AgentExamples } from "@/components/rows/agent/agent-examples";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  AGENT_PROMPT_MAX,
  AGENT_PROMPT_MIN,
  agentExamplePatch,
  describeScopeChange,
  isOwnWords,
  offeredExamples,
  type AgentExample,
} from "@/lib/rows/agent";
import type { AgentStatus, Collection, CollectionInput } from "@/lib/types";

/** What the row should do, in the owner's words, with examples under the box. */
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
  // Asks first when an example would replace typed words, or change who a saved row's list is for.
  const replaces = (example: AgentExample) => {
    const scopeChange =
      collection && example.scope !== input.agent_scope && example.scope !== collection.agent_scope
        ? describeScopeChange(collection, example.scope)
        : null;
    if (!scopeChange && !isOwnWords(input.agent_prompt)) return null;
    return [
      "It replaces your request and the settings that go with it.",
      ...(scopeChange ? [...scopeChange.lines, scopeChange.plexNote] : []),
    ].join(" ");
  };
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
      <div className="rounded-md border">
        <SettingDisclosure title="Examples" defaultOpen={input.agent_prompt.trim() === ""}>
          <AgentExamples
            // This row makes new lists, so an example of a list to keep has nothing to set here.
            examples={offeredExamples(status).filter((example) => example.cadence === "new")}
            replaces={replaces}
            onUse={(example) => set(agentExamplePatch(example, status))}
          />
        </SettingDisclosure>
      </div>
    </div>
  );
}
