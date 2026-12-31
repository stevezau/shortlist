import { useId } from "react";
import { Link } from "react-router";

import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { aiConnected } from "@/lib/plans";
import { usePlans, useSettings } from "@/lib/queries";
import { AGENT_PROMPT_MAX } from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import type { CollectionInput } from "@/lib/types";

/** What the owner asks the AI to pick for a trailer row, in their own words. */
export function RowLookForField({
  input,
  set,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
}) {
  const id = useId();
  const settings = useSettings();
  const plans = usePlans();
  // With the plan unread, the box stays: the words are only used once an AI is there.
  const noAi = settings.data && !plans.isPending && !plans.isError && !aiConnected(settings.data, plans.data.plan);
  return (
    <div className="space-y-1.5 border-t pt-4">
      <Label htmlFor={id}>Tell the AI what to look for</Label>
      <Textarea
        id={id}
        rows={3}
        maxLength={AGENT_PROMPT_MAX}
        value={input.agent_prompt}
        placeholder="Award winners and big new shows. Nothing scary."
        disabled={noAi && !input.agent_prompt}
        aria-describedby={`${id}-hint`}
        onChange={(event) => set({ agent_prompt: event.target.value })}
      />
      <p id={`${id}-hint`} className="text-sm text-muted-foreground">
        {noAi ? (
          <>
            This needs an AI.{" "}
            <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-4">
              Connect one
            </Link>
          </>
        ) : (
          "Leave it empty to go by what each person watches."
        )}
      </p>
    </div>
  );
}
