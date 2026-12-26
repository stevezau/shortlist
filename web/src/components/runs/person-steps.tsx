import { Check, Circle } from "lucide-react";

import { PersonStatusIcon } from "@/components/runs/person-status-icon";
import { personSteps } from "@/lib/runs/run-stages";
import type { RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";
import { clockTime } from "@/lib/when";

/** A person's build while it is running: each step, which one it is on, and what that step is doing. */
export function PersonSteps({ name, entries }: { name: string; entries: RunLogEntry[] }) {
  const steps = personSteps(entries);
  return (
    <div className="space-y-3">
      <ol aria-label={`${name}’s progress`} className="space-y-3.5 rounded-lg bg-muted/40 p-4">
        {steps.map((step) => (
          <li
            key={step.stage}
            aria-current={step.state === "active" ? "step" : undefined}
            className="grid grid-cols-[1.125rem_minmax(0,1fr)_auto] items-start gap-x-3 text-sm"
          >
            {step.state === "done" ? (
              <Check aria-hidden="true" className="mt-0.5 size-4 text-success" />
            ) : step.state === "active" ? (
              <PersonStatusIcon phase="working" className="mt-0.5 size-4 text-primary" />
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
      <p className="text-sm text-muted-foreground">Their picks show here once the row is written.</p>
    </div>
  );
}
