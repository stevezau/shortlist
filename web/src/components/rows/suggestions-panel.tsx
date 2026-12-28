import { useState } from "react";
import { useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { readableRowName } from "@/components/rows/row-name-parts";
import { DEFAULT_ROW_SLUG } from "@/lib/constants";
import { useCollections, useLibraries } from "@/lib/queries";
import { useAcceptSuggestion, useCheckSuggestions, useDeclineSuggestion, useSuggestions } from "@/lib/rows/suggestions";
import type { Suggestion } from "@/lib/types";

/** What accepting each kind does, on its button. */
const ACCEPT_LABELS: Record<Suggestion["kind"], string> = {
  fewer_people: "Choose people",
  new_agent_row: "Try it",
  refresh_days: "Refresh weekly",
  turn_off: "Turn off",
};

const STARTERS_DISMISSED_KEY = "shortlist.starterRowsDismissed";

function readDismissed(): boolean {
  try {
    return localStorage.getItem(STARTERS_DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
}

/** Suggested changes to the rows, above the list. Nothing is drawn when there is nothing to say. */
export function SuggestionsPanel() {
  const query = useSuggestions();
  const check = useCheckSuggestions();
  const accept = useAcceptSuggestion();
  const decline = useDeclineSuggestion();
  const navigate = useNavigate();
  const collections = useCollections();
  const libraries = useLibraries();
  // What the last accepted suggestion saved: its card is gone, so this is all that says so.
  const [done, setDone] = useState("");
  const [dismissed, setDismissed] = useState(readDismissed);
  const data = query.data;
  const failed = accept.error ?? decline.error ?? check.error;
  // A refused answer removes the suggestion, so its reason stays up even when that was the last one.
  const rows = collections.data;
  const onlyDefault = rows?.length === 1 && rows[0]?.slug === DEFAULT_ROW_SLUG;
  const offered = !dismissed && onlyDefault;
  if (!data || (data.suggestions.length === 0 && !failed && !done && !offered)) return null;

  const dismissStarters = () => {
    setDismissed(true);
    try {
      localStorage.setItem(STARTERS_DISMISSED_KEY, "1");
    } catch {
      // Not remembered; it is still gone until the page is loaded again.
    }
  };

  const onAccept = (suggestion: Suggestion) => {
    const saved = collections.data?.find((c) => c.id === suggestion.collection_id);
    const row = saved ? readableRowName(saved, libraries.data ?? []) : "That row";
    setDone("");
    accept.mutate(suggestion.id, {
      onSuccess: (accepted) => {
        if (accepted.kind === "refresh_days") setDone(`${row} now refreshes weekly.`);
        if (accepted.kind === "turn_off") setDone(`${row} is now off.`);
        if (accepted.kind === "fewer_people") void navigate(`/rows/${accepted.collection_id}#who-gets-it`);
        if (accepted.new_row) void navigate("/rows/new/full?template=ai-agent", { state: accepted.new_row });
      },
    });
  };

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
      {done && (
        <p role="status" className="mt-3 text-sm text-success">
          {done}
        </p>
      )}
      {offered && (
        <div role="group" aria-labelledby="starter-rows" className="mt-4 space-y-2">
          <h3 id="starter-rows" className="font-medium">
            Start with a set of rows
          </h3>
          <p className="text-sm text-muted-foreground">You have one row. Answer two questions to get more.</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => void navigate("/rows/suggested")}>
              Choose your rows
            </Button>
            <Button variant="ghost" className="text-muted-foreground" onClick={dismissStarters}>
              Not now
            </Button>
          </div>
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
