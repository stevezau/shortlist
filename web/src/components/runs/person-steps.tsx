import { Check, Circle, Loader2 } from "lucide-react";

import { deliveryPhase, personSteps } from "@/lib/runs/run-stages";
import type { RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";
import { clockTime } from "@/lib/when";

/** A person's build while it is running: each step, which one it is on, and what that step is doing. */
export function PersonSteps({ name, entries }: { name: string; entries: RunLogEntry[] }) {
  const steps = personSteps(entries);
  const latest = entries.at(-1);
  const writing = latest && deliveryPhase(latest.stage, latest.counts ?? {}) === "writing";
  return (
    <div className="max-w-2xl space-y-5">
      <ol aria-label={`${name}’s progress`} className="space-y-4">
        {steps.map((step) => (
          <li
            key={step.stage}
            aria-current={step.state === "active" ? "step" : undefined}
            className="grid grid-cols-[1.125rem_minmax(0,1fr)_auto] items-start gap-x-3 text-sm"
          >
            {step.state === "done" ? (
              <Check aria-hidden="true" className="mt-0.5 size-4 text-success" />
            ) : step.state === "active" ? (
              <Loader2 aria-hidden="true" className="mt-0.5 size-4 animate-spin motion-reduce:animate-none" />
            ) : (
              <Circle aria-hidden="true" className="mt-0.5 size-4 text-border-strong" />
            )}
            <span className="min-w-0">
              <span
                className={cn(
                  "block",
                  step.state === "active" ? "font-medium text-foreground" : step.state === "done" ? "text-muted-foreground" : "text-faint-foreground",
                )}
              >
                {step.label}
              </span>
              {step.detail && <span className="mt-0.5 block break-words text-muted-foreground">{step.detail}</span>}
            </span>
            {step.ts && (
              <time dateTime={step.ts} className="text-faint-foreground tabular-nums">
                {step.state === "active" ? `since ${clockTime(step.ts)}` : clockTime(step.ts)}
              </time>
            )}
          </li>
        ))}
      </ol>
      <p className="text-pretty text-sm text-muted-foreground">
        {writing
          ? "On a large TV library, removing several titles from a row can take a few minutes."
          : "Their titles show here once all their rows are built."}
      </p>
    </div>
  );
}
