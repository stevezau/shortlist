import { ChevronRight } from "lucide-react";
import { useId } from "react";

import { AgentFailure, AgentList } from "@/components/rows/agent/agent-result";
import { AgentTimeline } from "@/components/rows/agent/agent-timeline";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { formatDuration, plural } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import { personName } from "@/lib/people/user-names";
import { lookUps, runCost } from "@/lib/rows/agent";
import type { AgentRun, User } from "@/lib/types";

/** Said wherever a press starts the longer AI search with an AI that is paid for by use. */
export const MAY_COST = "It uses your AI provider, which may cost money.";

/** Who a search is for. For a person, the AI picks from what they watched. */
export function ForPerson({
  value,
  users,
  onChange,
}: {
  /** The id in the address, or null for anyone. */
  value: string | null;
  /** Undefined until they are read. */
  users: User[] | undefined;
  onChange: (id: string | null) => void;
}) {
  const id = useId();
  const unknown = value !== null && !users?.some((user) => String(user.id) === value);
  return (
    <div className="mr-1 flex items-center gap-2.5">
      <Label htmlFor={id}>For</Label>
      <Select id={id} className="w-36" value={value ?? ""} onChange={(event) => onChange(event.target.value || null)}>
        <option value="">Anyone</option>
        {unknown && <option value={value}>{users ? "Someone turned off or gone" : "Loading"}</option>}
        {users?.map((user) => (
          <option key={user.id} value={user.id}>
            {personName(user)}
          </option>
        ))}
      </Select>
    </div>
  );
}

/** The way on from results that miss. */
export function LookFurther({ onPlan, onLook }: { onPlan: boolean; onLook: () => void }) {
  return (
    <section
      aria-label="Look further"
      className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-xl border bg-card p-4"
    >
      <div className="min-w-0 flex-1 basis-64">
        <p className="font-medium">Not what you wanted?</p>
        <p className="text-sm text-muted-foreground">
          Your AI checks more titles and says why it chose each one. Takes a minute or two.
          {!onPlan && ` ${MAY_COST}`}
        </p>
      </div>
      <Button type="button" variant="outline" onClick={onLook}>
        Look further
      </Button>
    </section>
  );
}

/** What is searched for, how long it has taken, and each look-up as it happens. */
export function Working({ request, run }: { request: string; run: AgentRun | undefined }) {
  const now = useLiveClock(true);
  const looked = lookUps(run?.steps ?? []).length;
  const ms = run ? Math.max(0, now - Date.parse(run.started_at)) : 0;
  return (
    <section className="space-y-5 rounded-xl border bg-card p-4 sm:p-5" aria-labelledby="ai-working">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 border-b pb-4">
        <h2 id="ai-working" className="sr-only">
          Looking for titles
        </h2>
        <p className="min-w-0 font-medium [overflow-wrap:anywhere]">{request}</p>
        <p className="shrink-0 text-sm tabular-nums text-muted-foreground">
          {formatDuration(ms, "words")}, {plural(looked, "look-up")}
        </p>
      </div>
      <AgentTimeline steps={run?.steps ?? []} working />
      <p className="text-sm text-muted-foreground">This can take a minute or two.</p>
    </section>
  );
}

/** The look-ups of a finished run and what it took, folded away under its list. */
function HowItGotHere({ run, open = false }: { run: AgentRun; open?: boolean }) {
  const looked = lookUps(run.steps).length;
  if (looked === 0) return null;
  return (
    <details open={open} className="group rounded-xl border bg-card">
      <summary className="flex cursor-pointer list-none items-center gap-3 rounded-xl p-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        <span className="font-medium">How it got here</span>
        <span className="text-muted-foreground">{plural(looked, "look-up")}</span>
      </summary>
      <div className="space-y-4 border-t p-4">
        <AgentTimeline steps={run.steps} />
        {run.status === "ok" && <p className="text-sm text-muted-foreground">{runCost(run)}</p>}
      </div>
    </details>
  );
}

export function Answer({ run, heading, onMakeRow }: { run: AgentRun; heading: string; onMakeRow?: () => void }) {
  if (run.status === "ok") {
    return (
      <AgentList
        run={run}
        heading={heading}
        level={2}
        lookedUp={<HowItGotHere run={run} />}
        action={
          onMakeRow && (
            <div className="space-y-1 sm:text-right">
              <Button type="button" variant="outline" onClick={onMakeRow}>
                Make an AI row from this
              </Button>
              <p className="text-xs text-muted-foreground">An AI row asks again each week, so its titles change.</p>
            </div>
          )
        }
      />
    );
  }
  return (
    <AgentFailure
      run={run}
      level={2}
      // Open: with no list, what it tried is all there is to see.
      lookedUp={<HowItGotHere run={run} open />}
      message={
        run.status === "capped"
          ? "The AI looked at a lot and ran out of room before choosing. Ask for something narrower."
          : (run.error ?? "Nothing was picked. Try again.")
      }
    />
  );
}
