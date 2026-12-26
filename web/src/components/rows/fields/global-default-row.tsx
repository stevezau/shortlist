import { useId, type ReactNode } from "react";

import { Button } from "@/components/ui/button";

/**
 * One inheritable setting's line: its name, what it is set to while the row follows the server, and
 * the button that switches between that and the row's own value.
 *
 * The global's ACTUAL value is spelled out while the row follows it. Without the value, a row that
 * inherits tells you only that it inherits — you would have to leave the page, find the setting, and
 * come back to learn what you agreed to. Where to change the default is said once, in the list's header.
 */
export function GlobalDefaultToggle({
  heading,
  name,
  inheriting,
  globalValue,
  onChange,
  disabledReason = null,
}: {
  /** The setting's name, which leads the line. */
  heading: ReactNode;
  /** The same name as plain text, for the button's accessible name. */
  name: string;
  inheriting: boolean;
  /** The resolved global, already formatted for reading ("0% — never re-suggest"). Null while
   *  settings are still loading, which renders the line with no claim about the value. */
  globalValue: string | null;
  /** True to follow the global again (Use default), false to set the row's own (Change). */
  onChange: (inheriting: boolean) => void;
  /** Why the row can't go back to the global right now; null when it can. */
  disabledReason?: string | null;
}) {
  const reasonId = useId();
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="min-w-0 text-sm font-medium sm:w-52">{heading}</div>
        {inheriting && globalValue !== null && (
          <span className="min-w-0 text-sm text-muted-foreground">{globalValue}</span>
        )}
        <span className="ml-auto flex items-center">
          <Button
            type="button"
            variant={inheriting ? "outline" : "ghost"}
            size="sm"
            aria-label={inheriting ? `Change ${name}` : `Use default for ${name}`}
            disabled={disabledReason !== null}
            aria-describedby={disabledReason !== null ? reasonId : undefined}
            onClick={() => onChange(!inheriting)}
          >
            {inheriting ? "Change" : "Use default"}
          </Button>
        </span>
      </div>
      {disabledReason !== null && (
        <p id={reasonId} className="text-xs text-muted-foreground">
          {disabledReason}
        </p>
      )}
    </div>
  );
}
