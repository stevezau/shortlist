import { useState } from "react";

import { Button } from "@/components/ui/button";

/** The question asked before requests go on: whether anything is sent without the owner. */
export function SwitchOnRequests({
  viaSeerr,
  maxPerRun,
  wantedBy,
  onSwitchOn,
  onCancel,
}: {
  viaSeerr: boolean;
  maxPerRun: number;
  /** How many people must want a title before it is sent without asking. */
  wantedBy: number;
  onSwitchOn: (autoSend: boolean) => void;
  onCancel: () => void;
}) {
  const [autoSend, setAutoSend] = useState(false);
  const titles = wantedBy > 1 ? `Well rated titles that ${wantedBy} people want` : "Well rated titles";
  const choices = [
    { value: false, label: "Ask me first", hint: "Titles wait on the Requests page until you approve them." },
    {
      value: true,
      label: "Send them for me",
      hint: `${titles} go to ${viaSeerr ? "Overseerr" : "Radarr or Sonarr"} by themselves, up to ${maxPerRun} a run. The rest wait for you.`,
    },
  ];

  return (
    <div className="space-y-3 border-t pt-5">
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">
          When people want a title you don’t have, what should Shortlist do?
        </legend>
        {choices.map((choice) => (
          <label key={choice.label} className="flex cursor-pointer items-start gap-3 rounded-lg border bg-card p-3">
            <input
              type="radio"
              name="requests-approval"
              className="mt-0.5 size-4 shrink-0 accent-foreground"
              checked={autoSend === choice.value}
              onChange={() => setAutoSend(choice.value)}
            />
            <span className="space-y-1">
              <span className="block text-sm font-medium">{choice.label}</span>
              <span className="block text-sm text-muted-foreground">{choice.hint}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">You can change this later on this page.</p>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
          <Button onClick={() => onSwitchOn(autoSend)}>Switch on requests</Button>
        </div>
      </div>
    </div>
  );
}
