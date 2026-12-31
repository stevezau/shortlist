import { Check, Circle, Loader2, Minus } from "lucide-react";

import { plural } from "@/lib/format";
import {
  deliveryPhase,
  personRowsSoFar,
  personSteps,
  writeChange,
  writtenChange,
  type PersonRowProgress,
} from "@/lib/runs/run-stages";
import type { RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";
import { clockTime } from "@/lib/when";

/** "TV Shows: 6 added", or the library alone when the write changes nothing that is counted. */
function named(library: string, change: string): string {
  return change ? `${library}: ${change}` : library;
}

/** What one row is doing, or what it came to. Nothing for a finished row with no write lines: a dry run sends none,
 *  and a real run can reorder or rename without one. */
function rowLine(row: PersonRowProgress): string | null {
  switch (row.state) {
    case "choosing":
      return row.candidates === undefined ? "Choosing titles" : `Choosing from ${plural(row.candidates, "candidate")}`;
    case "waiting":
      return "Waiting for Plex";
    case "writing":
      return `Writing to ${named(row.current!.library, writeChange(row.current!.counts))}`;
    case "done":
      return row.writes.length === 0
        ? null
        : `${row.writes.map(({ library, counts }) => named(library, writtenChange(counts))).join(". ")}.`;
    case "nothing":
      return "Nothing to build";
  }
}

/** The one thing worth knowing about the wait they are in. */
function hint(latest: RunLogEntry | undefined): string {
  const delivery = latest && deliveryPhase(latest.stage, latest.counts ?? {});
  if (delivery === "writing") return "On a large TV library, removing several titles from a row can take a few minutes.";
  if (delivery === "waiting") return "Shortlist writes to Plex one row at a time, so people queue here.";
  return "Their titles show here once all their rows are built.";
}

const ITEM = "grid grid-cols-[1.125rem_minmax(0,1fr)_auto] items-start gap-x-3 text-sm";
/** A second line under the label, across the time column too, so the time never squeezes it. */
const DETAIL = "col-span-2 col-start-2 mt-0.5 min-w-0 break-words text-muted-foreground";
const SPINNER = "mt-0.5 size-4 animate-spin motion-reduce:animate-none";

/** A person's build while it is running: each step, which one it is on, and what has happened to each row. */
export function PersonSteps({ name, entries }: { name: string; entries: RunLogEntry[] }) {
  const steps = personSteps(entries);
  const rows = personRowsSoFar(entries);
  return (
    <div className="space-y-5">
      <div className="grid gap-8 xl:grid-cols-2">
        <div className="min-w-0 space-y-3">
          <h3 className="text-sm font-medium">Steps</h3>
          <ol aria-label={`${name}’s progress`} className="space-y-4">
            {steps.map((step) => (
              <li key={step.stage} aria-current={step.state === "active" ? "step" : undefined} className={ITEM}>
                {step.state === "done" ? (
                  <Check aria-hidden="true" className="mt-0.5 size-4 text-success" />
                ) : step.state === "active" ? (
                  <Loader2 aria-hidden="true" className={SPINNER} />
                ) : (
                  <Circle aria-hidden="true" className="mt-0.5 size-4 text-border-strong" />
                )}
                <span
                  className={cn(
                    "min-w-0",
                    step.state === "active" ? "font-medium text-foreground" : step.state === "done" ? "text-muted-foreground" : "text-faint-foreground",
                  )}
                >
                  {step.label}
                </span>
                {step.ts && (
                  <time dateTime={step.ts} className="text-faint-foreground tabular-nums">
                    {step.state === "active" ? `since ${clockTime(step.ts)}` : clockTime(step.ts)}
                  </time>
                )}
                {step.detail && <span className={DETAIL}>{step.detail}</span>}
              </li>
            ))}
          </ol>
        </div>
        {rows.length > 0 && (
          <div className="min-w-0 space-y-3">
            <h3 className="text-sm font-medium">Rows so far</h3>
            <ul aria-label="Rows so far" className="space-y-4">
              {rows.map((row, index) => {
                const unfinished = row.state !== "done" && row.state !== "nothing";
                const line = rowLine(row);
                return (
                  <li key={index} className={ITEM}>
                    {row.state === "done" ? (
                      <Check aria-hidden="true" className="mt-0.5 size-4 text-success" />
                    ) : row.state === "nothing" ? (
                      <Minus aria-hidden="true" className="mt-0.5 size-4 text-border-strong" />
                    ) : (
                      <Loader2 aria-hidden="true" className={SPINNER} />
                    )}
                    <span
                      className={cn(
                        "col-span-2 min-w-0 break-words",
                        unfinished ? "font-medium text-foreground" : "text-muted-foreground",
                      )}
                    >
                      {row.name}
                    </span>
                    {line && <span className={DETAIL}>{line}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </div>
      <p className="max-w-prose text-pretty text-sm text-muted-foreground">{hint(entries.at(-1))}</p>
    </div>
  );
}
