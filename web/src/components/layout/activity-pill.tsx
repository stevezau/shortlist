import { useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { useRef, useState } from "react";
import { NavLink } from "react-router";

import { api } from "@/lib/api";
import { queryKeys, useUsers } from "@/lib/queries";
import { runOutcome } from "@/lib/runs/run-outcome";
import { describeStage } from "@/lib/runs/run-stages";
import { useSSE } from "@/lib/sse";
import type { Run } from "@/lib/types";
import { personName } from "@/lib/people/user-names";
import { cn } from "@/lib/utils";

interface Activity {
  text: string;
  tone: "active" | "ok" | "error";
  /** Set while a run step shows: the run it belongs to, and who or what it is about, as sent. */
  step?: { runId?: number; who: string };
}

const LINGER_MS = 8_000;
/** How often a showing step checks that its run is still going. */
const RUN_CHECK_MS = 5_000;
/** The newest runs are checked, so a run queued behind the one on screen does not hide it. */
const RUNS_CHECKED = 10;

/** Whether this list shows the run as ended. Ending is final, so an older read can be trusted. */
function hasEnded(runs: Run[] | undefined, runId: number | undefined): boolean {
  return runs?.some((run) => run.id === runId && run.finished_at) ?? false;
}

const RUN_PILL_TEXT = {
  ok: "run finished, ok",
  stopped: "run stopped",
  failed: "run failed",
} as const;

/**
 * Live "what is Shortlist doing right now" pill, pinned in the sidebar on every
 * page — a run at 03:30 or one started from another tab is visible wherever
 * you are, not only if you happen to be watching the Runs page.
 *
 * The shell's own subscription sits beside the page's: a second listener, not a
 * second connection (`lib/sse.ts` shares one EventSource), so activity is never
 * invisible. Terminal states linger briefly, then the pill
 * disappears — no activity means Shortlist is idle.
 */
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
    // What it shows may be over, and nothing will say so. A live run's next step brings it back.
    onReconnect: () => {
      if (clearTimer.current) clearTimeout(clearTimer.current);
      setActivity(null);
    },
    onRunUserStage: (event) =>
      show({
        text: describeStage(event.stage, event.counts ?? {}),
        tone: "active",
        step: { runId: event.run_id ?? undefined, who: event.user },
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

  // `run.finished` can be lost while the stream still looks fine, or before it is back, which would
  // leave the last step spinning. While a step shows, the run itself is checked too.
  const step = activity?.step;
  const runs = useQuery({
    queryKey: [...queryKeys.runs, "pill"] as const,
    queryFn: () => api.getRuns(undefined, undefined, RUNS_CHECKED),
    enabled: step !== undefined,
    refetchInterval: (query) => (hasEnded(query.state.data, step?.runId) ? false : RUN_CHECK_MS),
  });
  const users = useUsers();

  if (!activity || hasEnded(runs.data, step?.runId)) return null;

  // `who` is a person's slug, or a name of its own for a server-wide step ("Shortlist", a library).
  const person = users.data?.find((user) => user.slug === step?.who);
  // A row for everyone runs under a made-up slug, which means nothing to the owner.
  const who = person ? personName(person) : step?.who.startsWith("shared_") ? null : step?.who;
  const text = who ? `${who}: ${activity.text}` : activity.text;

  if (compact) {
    return (
      <NavLink
        to="/runs"
        title={text}
        aria-label={text}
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
      title={text}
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
      <span className="line-clamp-2 min-w-0 break-words">{text}</span>
    </NavLink>
  );
}
