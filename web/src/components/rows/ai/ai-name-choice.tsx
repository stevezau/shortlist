import { useId, useState } from "react";

import { TemplateVarsHint } from "@/components/rows/template-vars-hint";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ROW_NAME_MAX } from "@/lib/constants";
import { isAiNamed } from "@/lib/placeholders";
import { aiRowNameTemplate } from "@/lib/rows/row-templates";

/**
 * What an AI row is called on Plex: the name the AI gives each list, or the owner's own.
 *
 * The first is stored as a name made of the theme placeholders, which mean nothing to someone adding a row, so
 * the box shows only for a name of their own.
 */
export function AiNameChoice({
  value,
  onChange,
  agent,
}: {
  value: string;
  onChange: (name: string) => void;
  /** The AI makes a new list on a schedule, so the row is named again each time. */
  agent: boolean;
}) {
  const id = useId();
  const [own, setOwn] = useState(() => !isAiNamed(value));
  // Kept so looking at the other answer costs nothing.
  const [typed, setTyped] = useState(own ? value : "");
  const [aiName] = useState(() => (own ? aiRowNameTemplate(agent) : value));
  const example = agent ? "✨ Trending Now" : "🌫️ Small Town Secrets";

  return (
    <div role="radiogroup" aria-label="Row name" className="space-y-3">
      <div className="space-y-1">
        <label className="flex cursor-pointer items-center gap-2 text-sm font-medium">
          <input
            type="radio"
            name={id}
            checked={!own}
            aria-describedby={`${id}-ai`}
            onChange={() => {
              setOwn(false);
              onChange(aiName);
            }}
          />
          Let the AI name it
        </label>
        <p id={`${id}-ai`} className="pl-5 text-sm text-muted-foreground">
          {agent ? "It picks a name each time it makes a list" : "It picks a name when it writes the list"}, such as “
          {example}”.
        </p>
      </div>
      <div className="space-y-2">
        <label className="flex cursor-pointer items-center gap-2 text-sm font-medium">
          <input
            type="radio"
            name={id}
            checked={own}
            onChange={() => {
              setOwn(true);
              onChange(typed);
            }}
          />
          Use my own name
        </label>
        {own && (
          <div className="space-y-2 pl-5">
            <Label htmlFor={`${id}-name`} className="sr-only">
              Your name for the row
            </Label>
            <Input
              id={`${id}-name`}
              value={value}
              maxLength={ROW_NAME_MAX}
              onChange={(event) => {
                setTyped(event.target.value);
                onChange(event.target.value);
              }}
              placeholder="e.g. ✨ Hidden Gems"
            />
            <TemplateVarsHint themed />
          </div>
        )}
      </div>
    </div>
  );
}
