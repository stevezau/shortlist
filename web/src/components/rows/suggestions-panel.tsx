import { useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { useAcceptSuggestion, useCheckSuggestions, useDeclineSuggestion, useSuggestions } from "@/lib/rows/suggestions";
import type { Suggestion } from "@/lib/types";

/** What accepting each kind does, on its button. */
const ACCEPT_LABELS: Record<Suggestion["kind"], string> = {
  fewer_people: "Choose people",
  new_agent_row: "Try it",
  refresh_days: "Accept",
  turn_off: "Turn off",
};

/** Suggested changes to the rows, above the list. Nothing is drawn when there is nothing to say. */
export function SuggestionsPanel() {
  const query = useSuggestions();
  const check = useCheckSuggestions();
  const accept = useAcceptSuggestion();
  const decline = useDeclineSuggestion();
  const navigate = useNavigate();
  const data = query.data;
  const failed = accept.error ?? decline.error ?? check.error;
  // A refused answer removes the suggestion, so its reason stays up even when that was the last one.
  if (!data || (data.suggestions.length === 0 && !failed)) return null;

  const onAccept = (suggestion: Suggestion) =>
    accept.mutate(suggestion.id, {
      onSuccess: (accepted) => {
        if (accepted.kind === "fewer_people") void navigate(`/rows/${accepted.collection_id}#who-gets-it`);
        if (accepted.new_row) void navigate("/rows/new/full?template=ai-agent", { state: accepted.new_row });
      },
    });

  return (
    <section aria-labelledby="suggestions" className="mb-6 rounded-xl border bg-card p-4 shadow-elevated sm:p-6">
      <div className="flex flex-col items-start gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 id="suggestions" className="text-lg font-semibold">
            Suggestions
          </h2>
          <p className="text-sm text-muted-foreground">
            Shortlist checks how your rows are used once a week. Nothing changes until you accept.
          </p>
        </div>
        <Button
          variant="outline"
          className="shrink-0"
          loading={check.isPending}
          onClick={() => {
            accept.reset();
            decline.reset();
            check.mutate();
          }}
        >
          Check now
        </Button>
      </div>
      {failed && (
        <div className="mt-3">
          <MutationAlert error={failed} fallback="That didn’t work. Try again." />
        </div>
      )}
      {data.suggestions.length > 0 && (
        <ul aria-label="Suggestions" className="mt-2 divide-y">
          {data.suggestions.map((suggestion) => (
            <li
              key={suggestion.id}
              className="flex flex-col gap-2 py-3 md:flex-row md:items-center md:justify-between md:gap-6"
            >
              <div className="min-w-0 break-words">
                <p className="font-medium">{suggestion.title}</p>
                <p className="text-sm text-muted-foreground">{suggestion.reason}</p>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button
                  variant="outline"
                  aria-label={`${ACCEPT_LABELS[suggestion.kind]}: ${suggestion.title}`}
                  loading={accept.isPending && accept.variables === suggestion.id}
                  disabled={accept.isPending || decline.isPending}
                  onClick={() => onAccept(suggestion)}
                >
                  {ACCEPT_LABELS[suggestion.kind]}
                </Button>
                <Button
                  variant="ghost"
                  className="text-muted-foreground"
                  aria-label={`Not now: ${suggestion.title}`}
                  loading={decline.isPending && decline.variables === suggestion.id}
                  disabled={accept.isPending || decline.isPending}
                  onClick={() => {
                    accept.reset();
                    decline.mutate(suggestion.id);
                  }}
                >
                  Not now
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
