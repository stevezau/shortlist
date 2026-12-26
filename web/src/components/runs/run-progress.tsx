import { ProgressBar } from "@/components/ui/progress-bar";
import { formatDuration, joinList, people, plural } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import { currentPhase, inFlight, peopleProgress } from "@/lib/runs/run-format";
import { sentenceCase } from "@/lib/runs/run-stages";
import type { RunDetail, RunLogEntry } from "@/lib/types";

/** How many of the people being built are named before "and N more". */
const NAMED = 3;

/** A run in flight: how far it has got and who it is on. Who is at which step is the People tab's. */
export function RunProgress({ run, entries }: { run: RunDetail; entries: RunLogEntry[] }) {
  const now = useLiveClock(!run.finished_at);
  if (run.finished_at) return null;

  const began = run.began_at ? Date.parse(run.began_at) : NaN;
  const elapsed = Number.isFinite(began) ? Math.max(0, now - began) : null;
  const phase = currentPhase(run, entries);
  const progress = peopleProgress(run, entries);
  const names = inFlight(run, entries).map((person) => person.name);
  const rest = names.length - NAMED;
  const working =
    rest > 0 ? `${names.slice(0, NAMED).join(", ")} and ${plural(rest, "more person", "more people")}` : joinList(names);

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
    // With nobody left to name, the shared rows are what is still being built.
    detail = working ? `Working on ${working}` : progress.done === progress.total && phase ? sentenceCase(phase.label) : "";
  } else if (phase) {
    title = sentenceCase(phase.label);
  }

  return (
    <section aria-label="Live run progress" className="rounded-xl border bg-card px-4 py-5 sm:px-6">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        {progress && (
          <p className="text-sm text-muted-foreground tabular-nums">
            {progress.done} of {people(progress.total)}
          </p>
        )}
      </div>
      {progress && <ProgressBar done={progress.done} total={progress.total} label="People done" className="mt-3 h-1.5 bg-secondary" />}
      {(detail || elapsed !== null) && (
        <div className="mt-3 flex items-baseline justify-between gap-4 text-sm text-muted-foreground">
          <p className="min-w-0">{detail}</p>
          {elapsed !== null && <p className="shrink-0 tabular-nums">{formatDuration(elapsed)}</p>}
        </div>
      )}
    </section>
  );
}
