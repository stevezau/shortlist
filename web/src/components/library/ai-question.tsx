import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { AI_SEARCH } from "@/lib/library-ai";
import { useSaveSettings } from "@/lib/queries";

const ANSWERED_KEY = "shortlist.library.ai-asked";

function wasAnswered(): boolean {
  try {
    return localStorage.getItem(ANSWERED_KEY) === "1";
  } catch {
    return false;
  }
}

/** Asks once, at the first search it would help with, whether the owner's AI may read what they type. */
export function AiQuestion({ onAnswered }: { onAnswered: () => void }) {
  const [answered, setAnswered] = useState(wasAnswered);
  const save = useSaveSettings();
  if (answered) return null;
  const done = () => {
    setAnswered(true);
    try {
      localStorage.setItem(ANSWERED_KEY, "1");
    } catch {
      // Without storage it is asked again next time.
    }
    onAnswered();
  };
  return (
    <section aria-labelledby="ai-question" className="space-y-3 rounded-xl border bg-card p-4">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <div className="min-w-0 flex-1 basis-64">
          <h2 id="ai-question" className="font-medium">
            Let your AI help with searches?
          </h2>
          <p className="text-sm text-muted-foreground">
            For each search it gets your words and filters, not your titles. You can change this in Settings.
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            type="button"
            loading={save.isPending}
            onClick={() => save.mutate({ [AI_SEARCH]: true }, { onSuccess: done })}
          >
            Turn on
          </Button>
          <Button type="button" variant="outline" disabled={save.isPending} onClick={done}>
            No thanks
          </Button>
        </div>
      </div>
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
    </section>
  );
}
