import { StatusCell, StatusRow } from "@/components/status-strip";
import { ProgressBar } from "@/components/ui/progress-bar";
import { formatDuration, formatTimer, people } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import { useRuns } from "@/lib/queries";
import { currentPhase, lastRunLikeThis, peopleProgress } from "@/lib/runs/run-format";
import { liveCounts } from "@/lib/runs/run-people";
import { sentenceCase } from "@/lib/runs/run-stages";
import type { RunDetail, RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";

/** The strip's columns from `lg`, by how many cells it has. Whole class names: Tailwind cannot see a built one. */
const COLUMNS: Record<number, string> = { 4: "lg:grid-cols-4", 5: "lg:grid-cols-5", 6: "lg:grid-cols-6" };

/** A run in flight: how far it has got and how its people stand. Who is at which step is the People tab's. */
export function RunProgress({ run, entries }: { run: RunDetail; entries: RunLogEntry[] }) {
  // A finished run has no strip, so it neither ticks nor asks for the runs list.
  return run.finished_at ? null : <LiveStrip run={run} entries={entries} />;
}

function LiveStrip({ run, entries }: { run: RunDetail; entries: RunLogEntry[] }) {
  const now = useLiveClock(true);
  const { data: runs } = useRuns();

  const began = run.began_at ? Date.parse(run.began_at) : NaN;
  const elapsed = Number.isFinite(began) ? Math.max(0, now - began) : null;
  const last = lastRunLikeThis(runs, run);
  const lastTook = last ? Date.parse(last.finished_at!) - Date.parse(last.began_at!) : null;
  const phase = currentPhase(run, entries);
  const progress = peopleProgress(run, entries);
  const counts = liveCounts(run, entries);

  let title = "Starting";
  let detail = "";
  if (run.status === "queued" || (!phase && !progress && !run.began_at)) {
    title = "Queued";
    detail = "Waiting to start";
  } else if (phase?.tail) {
    title = "Finishing up";
    detail = sentenceCase(phase.label);
  } else if (progress) {
    title = "Building rows";
    // With everyone finished, the shared rows are what is still being built.
    detail = progress.done === progress.total && phase ? sentenceCase(phase.label) : "";
  } else if (phase) {
    title = sentenceCase(phase.label);
  }

  return (
    <section aria-label="Live run progress" className="overflow-hidden rounded-xl border bg-card">
      <div className="px-4 py-5 sm:px-6">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
          {elapsed !== null && (
            <p className="text-sm text-muted-foreground tabular-nums">
              <span className="font-medium text-foreground">{formatTimer(elapsed) || "0s"}</span> so far.
              {lastTook !== null && ` The last successful run of the same people and rows took ${formatDuration(lastTook)}.`}
            </p>
          )}
        </div>
        {detail && <p className="mt-1 text-sm text-muted-foreground">{detail}</p>}
        {counts && (
          <ProgressBar
            done={counts.done + counts.failed + counts.skipped}
            total={counts.total}
            active={counts.working}
            label="People done"
            className="mt-3 h-1.5 bg-secondary"
          />
        )}
      </div>
      {counts && (
        <div className="border-t">
          <StatusRow
            // Two across on a phone too: one a line would push the people list off the first screen.
            className={cn(
              "grid-cols-2 [&>*:last-child:nth-child(odd)]:col-span-2",
              COLUMNS[4 + Number(counts.failed > 0) + Number(counts.skipped > 0)],
              "lg:[&>*:last-child:nth-child(odd)]:col-span-1",
            )}
          >
            <StatusCell
              testId="live-done"
              label="Done"
              value={
                <>
                  {counts.done}{" "}
                  <span className="text-[13px] font-normal text-muted-foreground">of {people(counts.total)}</span>
                </>
              }
            />
            <StatusCell testId="live-working" label="Working now" value={counts.working} />
            <StatusCell testId="live-waiting" label="Waiting" value={counts.waiting} />
            {counts.failed > 0 && <StatusCell testId="live-failed" label="Failed" value={counts.failed} />}
            {counts.skipped > 0 && <StatusCell testId="live-skipped" label="Skipped" value={counts.skipped} />}
            <StatusCell testId="live-added" label="New titles so far" value={counts.added.toLocaleString()} />
          </StatusRow>
        </div>
      )}
    </section>
  );
}
