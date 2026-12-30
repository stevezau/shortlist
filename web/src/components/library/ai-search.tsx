import { useId } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { AI_SEARCH } from "@/lib/library-ai";
import { useSaveSettings } from "@/lib/queries";

/** Lets the owner's AI read what they type here. Shown only with an AI connected. */
export function AiSearchSwitch({ on }: { on: boolean }) {
  const save = useSaveSettings();
  const id = useId();
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Switch
          id={id}
          checked={save.isPending ? save.variables[AI_SEARCH] === true : on}
          aria-describedby={`${id}-sent`}
          onCheckedChange={(next) => save.mutate({ [AI_SEARCH]: next })}
        />
        <Label htmlFor={id}>Use AI to understand searches</Label>
        <p id={`${id}-sent`} className="text-sm text-muted-foreground">
          Your AI gets your words, your filters, and the names of your genres and countries. It never gets your titles.
        </p>
      </div>
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
    </div>
  );
}
