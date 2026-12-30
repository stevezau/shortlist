import { useState } from "react";

import { Input } from "@/components/ui/input";
import { describeCron, neverRuns, parseNaturalSchedule } from "@/lib/cron";

/**
 * The "Custom" schedule box, shared by every schedule picker in the app.
 *
 * One field takes either form: plain English ("every 4 hours", "mondays at 9pm") or a raw cron
 * expression. Whatever is typed, the line underneath says what it will actually do and what gets
 * saved, so a schedule is never committed on trust. Nothing is saved until the input parses — a
 * typo is never saved only to be silently replaced by the scheduler's built-in default.
 */
export function CronInput({
  value,
  onChange,
  id,
  ariaLabel,
  example = "every 4 hours",
  hint = "Try “every 30 minutes” or “mondays at 9pm”. Cron works too.",
  refuse,
}: {
  value: string;
  onChange: (cron: string) => void;
  example?: string;
  hint?: string;
  /** Why a schedule that can be read is still not one to save here, or null. */
  refuse?: (cron: string) => string | null;
} & (
  | { id: string; ariaLabel?: never }
  | { id?: never; ariaLabel: string }
)) {
  const [draft, setDraft] = useState(value);
  const trimmed = draft.trim();
  const cron = parseNaturalSchedule(draft);
  const description = cron ? describeCron(cron) : "";
  const impossible = cron !== null && neverRuns(cron);
  const refused = cron && !impossible ? refuse?.(cron) : null;

  const commit = () => {
    if (!cron || impossible || refused) return;
    setDraft(cron);
    // Leaving the box without changing it must write nothing: on a job still on its built-in
    // schedule, saving the time it shows would pin it there.
    if (cron !== value) onChange(cron);
  };

  return (
    // Full width so that inside a wrapping row (the Jobs frequency pickers) this drops onto its own
    // line rather than being squeezed beside the presets, where the hint would wrap to four lines.
    <div className="w-full space-y-1">
      <Input
        id={id}
        aria-label={ariaLabel}
        className="h-8 w-52 font-mono text-xs"
        placeholder={example}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          // Through blur, so Enter followed by leaving the box saves once.
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
      {trimmed !== "" &&
        (impossible ? (
          <p className="text-xs text-destructive-text">
            This schedule never runs: that day doesn’t exist in that month. Pick another date. It isn’t saved.
          </p>
        ) : refused ? (
          <p className="text-xs text-destructive-text">{refused} It isn’t saved.</p>
        ) : cron ? (
          <p className="text-xs text-muted-foreground">
            {description || `Runs on ${cron}`}
            {cron !== trimmed && (
              <>
                {" "}
                (saved as <span className="font-mono">{cron}</span>)
              </>
            )}
          </p>
        ) : (
          <p className="text-xs text-destructive-text">
            Can’t read that schedule. It isn’t saved.
          </p>
        ))}
      {/* Always visible, never state-dependent: the box normally opens with a cron already in it,
          so a hint that only showed when empty was a hint nobody ever saw. */}
      <p className="text-xs text-muted-foreground">{hint}</p>
    </div>
  );
}
