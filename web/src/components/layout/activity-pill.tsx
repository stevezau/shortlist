import { Loader2 } from "lucide-react";
import { useRef, useState } from "react";
import { NavLink } from "react-router";

import { runOutcome } from "@/lib/run-outcome";
import { describeStage } from "@/lib/run-stages";
import { useSSE } from "@/lib/sse";
import { cn } from "@/lib/utils";

interface Activity {
  text: string;
  tone: "active" | "ok" | "error";
}

const LINGER_MS = 8_000;

/**
 * Live "what is Shortlist doing right now" pill, pinned in the sidebar on every
 * page — a run at 03:30 or one started from another tab is visible wherever
 * you are, not only if you happen to be watching the Runs page.
 *
 * This is the ONE deliberate exception to the one-EventSource-per-page rule
 * (rules/frontend.md): the shell holds a second, app-wide subscription so
 * activity is never invisible. Terminal states linger briefly, then the pill
 * disappears — no activity means Shortlist is idle.
 */
const RUN_PILL_TEXT = {
  ok: "run finished, ok",
  stopped: "run stopped",
  failed: "run failed",
} as const;

export function ActivityPill({ compact = false }: { compact?: boolean }) {
  const [activity, setActivity] = useState<Activity | null>(null);
  const clearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const show = (next: Activity, linger = false) => {
    if (clearTimer.current) {
      clearTimeout(clearTimer.current);
      clearTimer.current = null;
    }
    setActivity(next);
    if (linger) {
      clearTimer.current = setTimeout(() => setActivity(null), LINGER_MS);
    }
  };

  useSSE({
    onRunUserStage: (event) =>
      show({
        text: `${event.user}: ${describeStage(event.stage, event.counts ?? {})}`,
        tone: "active",
      }),
    onRunFinished: (event) =>
      show(
        {
          text: RUN_PILL_TEXT[runOutcome(event.status)],
          tone: runOutcome(event.status) === "failed" ? "error" : "ok",
        },
        true,
      ),
  });

  if (!activity) return null;

  if (compact) {
    return (
      <NavLink
        to="/runs"
        title={activity.text}
        aria-label={activity.text}
        className={cn(
          "mx-auto mb-1 flex h-9 w-9 items-center justify-center rounded-lg border transition-colors",
          activity.tone === "active" && "border-border-strong bg-elevated",
          activity.tone === "ok" && "border-success/40 bg-success/10",
          activity.tone === "error" && "border-destructive/40 bg-destructive/10",
        )}
      >
        {activity.tone === "active" ? (
          <Loader2 className="h-3 w-3 animate-spin text-primary motion-reduce:animate-none" aria-hidden="true" />
        ) : (
          <span
            aria-hidden="true"
            className={cn("h-2 w-2 rounded-full", activity.tone === "ok" ? "bg-success" : "bg-destructive")}
          />
        )}
      </NavLink>
    );
  }

  return (
    <NavLink
      to="/runs"
      // The pill truncates to the sidebar's width, and the useful half of the sentence — which row,
      // which library, what the write is — is the half that gets cut.
      title={activity.text}
      className={cn(
        "mx-3 mb-1 flex items-center gap-2 rounded-lg border px-3 py-2 text-xs transition-colors",
        activity.tone === "active" &&
          "border-border-strong bg-elevated text-foreground",
        activity.tone === "ok" && "border-success/40 bg-success/10",
        activity.tone === "error" && "border-destructive/40 bg-destructive/10",
      )}
    >
      {activity.tone === "active" ? (
        <Loader2
          className="h-3 w-3 shrink-0 animate-spin text-primary"
          aria-hidden="true"
        />
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            "h-2 w-2 shrink-0 rounded-full",
            activity.tone === "ok" ? "bg-success" : "bg-destructive",
          )}
        />
      )}
      <span className="line-clamp-2 min-w-0 break-words">{activity.text}</span>
    </NavLink>
  );
}
