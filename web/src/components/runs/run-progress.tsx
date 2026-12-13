import { Check, ChevronRight, Clock3, Info, Loader2, Minus, X } from "lucide-react";
import { Link } from "react-router";

import { RowName } from "@/components/rows/row-name";
import { rowDisplayName } from "@/lib/run-rows";
import { formatDuration } from "@/lib/format";
import { currentPhase, inFlight, peopleProgress } from "@/lib/run-format";
import { describeCounts, personStatus, sentenceCase } from "@/lib/run-stages";
import type { RunDetail, RunLogEntry } from "@/lib/types";
import { useLiveClock } from "@/lib/use-live-clock";
import { cn } from "@/lib/utils";
import { clockTime } from "@/lib/when";

const SECTION_LABEL = "text-xs font-semibold uppercase tracking-wide text-muted-foreground";

function personLink(slug: string): string {
  return `?user=${encodeURIComponent(slug)}#run-rows`;
}

/** One person the run is building right now: who, which row, and the step it is on. The whole line
 *  opens their row below. */
function WorkingPerson({ name, slug, entry }: { name: string; slug: string; entry: RunLogEntry | undefined }) {
  const counts = entry?.counts ?? {};
  const row = typeof counts.row === "string" ? counts.row : null;
  const library = typeof counts.library === "string" ? counts.library : undefined;
  const status = personStatus(entry?.stage ?? "", counts);
  // What the write changes is the one count worth a line here: an in-place update on a big library
  // runs for minutes, and "adding 10 titles" says why.
  const change =
    status.phase === "writing"
      ? describeCounts(Object.fromEntries(Object.entries(counts).filter(([key]) => key !== "row" && key !== "library")))
      : "";
  return (
    <li>
      <Link
        to={personLink(slug)}
        className="-mx-2 grid grid-cols-[1.75rem_minmax(0,1fr)_auto] items-center gap-x-3 rounded-lg px-2 py-2.5 transition-colors hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:grid-cols-[1.75rem_minmax(0,1fr)_14rem_0.875rem]"
      >
        <span aria-hidden="true" className="grid size-7 place-items-center rounded-full bg-accent text-xs font-semibold text-accent-foreground">
          {name.charAt(0).toUpperCase()}
        </span>{" "}
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium">{name}</span>{" "}
          {row && (
            <span className="block break-words text-sm text-muted-foreground">
              <RowName name={library ? row : rowDisplayName(row)} libraryName={library} className="font-normal" />
              {change && <>{" "}<span>· {change}</span></>}
            </span>
          )}
        </span>{" "}
        <span
          className={cn(
            "col-start-2 flex items-center gap-2 text-sm sm:col-start-auto",
            status.phase === "writing" ? "text-primary" : "text-muted-foreground",
          )}
        >
          {status.phase === "writing" ? (
            <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-primary" />
          ) : status.phase === "waiting" ? (
            <Clock3 aria-hidden="true" className="size-3.5 shrink-0" />
          ) : (
            <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin motion-reduce:animate-none" />
          )}
          {status.text}
        </span>
        <ChevronRight aria-hidden="true" className="hidden size-3.5 text-faint-foreground sm:block" />
      </Link>
    </li>
  );
}

/** The live view of a run in flight: how far it has got, who it is building now, and who is done. */
export function RunProgress({ run, entries }: { run: RunDetail; entries: RunLogEntry[] }) {
  const now = useLiveClock(!run.finished_at);
  const began = run.began_at ? Date.parse(run.began_at) : NaN;
  const elapsed = Number.isFinite(began) ? Math.max(0, now - began) : null;
  const phase = currentPhase(run, entries);
  const progress = peopleProgress(run, entries);
  const latest = new Map(entries.map((entry) => [entry.user, entry]));
  const phaseOf = (slug: string) => {
    const entry = latest.get(slug);
    return personStatus(entry?.stage ?? "", entry?.counts ?? {}).phase;
  };
  // Writes first: they are the slow part, and the people you are most likely watching.
  const working = inFlight(run, entries).sort((a, b) => Number(phaseOf(b.slug) === "writing") - Number(phaseOf(a.slug) === "writing"));
  const touchingPlex = working.some((person) => phaseOf(person.slug) !== "working");
  const processed = run.users.filter((person) => person.status !== "pending");
  const last = entries.at(-1);
  const percent = progress ? Math.min(100, Math.round((progress.done / progress.total) * 100)) : null;
  if (run.finished_at) return null;

  const queued = run.status === "queued";
  const title = queued
    ? "Queued"
    : phase?.tail
      ? "Finishing up"
      : progress
        ? "Building rows"
        : phase
          ? sentenceCase(phase.label)
          : run.began_at
            ? "Starting"
            : "Queued";
  const subtitle = queued ? "Waiting to start" : phase?.tail ? sentenceCase(phase.label) : null;

  return (
    <section aria-label="Live run progress" className="overflow-hidden rounded-xl border bg-card">
      <div className="space-y-3 px-4 py-5 sm:px-6">
        <div className="flex items-end justify-between gap-4">
          <div className="min-w-0">
            <h2 className="text-xl font-semibold tracking-tight">{title}</h2>
            {subtitle && <p className="mt-0.5 text-sm text-muted-foreground">{subtitle}</p>}
          </div>
          {progress && (
            <p className="shrink-0 text-sm text-muted-foreground tabular-nums">
              <span className="text-3xl font-semibold leading-none text-foreground">{progress.done}</span> of {progress.total}{" "}
              {progress.total === 1 ? "person" : "people"}
            </p>
          )}
        </div>
        {progress && (
          <div
            role="progressbar"
            aria-label="People done"
            aria-valuenow={progress.done}
            aria-valuemax={progress.total}
            aria-valuemin={0}
            className="h-1.5 overflow-hidden rounded-full bg-secondary"
          >
            <div className="h-full rounded-full bg-primary transition-[width] motion-reduce:transition-none" style={{ width: `${percent}%` }} />
          </div>
        )}
        {(elapsed !== null || last?.ts) && (
          <div className="flex flex-wrap justify-between gap-x-4 gap-y-1 text-sm text-muted-foreground tabular-nums">
            {elapsed !== null ? <span>{formatDuration(elapsed)} elapsed</span> : <span />}
            {last?.ts && <time dateTime={last.ts}>Updated {clockTime(last.ts)}</time>}
          </div>
        )}
        {/* The precise server phase for assistive technology, including shared-row work. */}
        {progress && !phase?.tail && <p className="sr-only">{phase?.label}</p>}
      </div>

      {working.length > 0 && (
        <div className="border-t px-4 pb-2 pt-4 sm:px-6">
          <p className={SECTION_LABEL}>Working on now</p>
          <ul aria-label="In progress" className="mt-1">
            {working.map((person) => (
              <WorkingPerson key={person.slug} name={person.name} slug={person.slug} entry={latest.get(person.slug)} />
            ))}
          </ul>
        </div>
      )}

      {processed.length > 0 && (
        <div className="border-t px-4 py-4 sm:px-6">
          <p className={SECTION_LABEL}>Done</p>
          <ul aria-label="Processed people" className="mt-2.5 flex flex-wrap gap-2">
            {processed.map((person) => {
              const outcome = person.error ? "failed" : person.status === "skipped" ? "skipped" : null;
              return (
                <li key={person.slug}>
                  <Link
                    to={personLink(person.slug)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-sm transition-colors hover:border-border-strong hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      outcome === "failed" ? "border-destructive/30 text-destructive-text" : outcome === "skipped" ? "text-muted-foreground" : "text-foreground",
                    )}
                  >
                    {outcome === "failed" ? (
                      <X aria-hidden="true" className="size-3.5" />
                    ) : outcome === "skipped" ? (
                      <Minus aria-hidden="true" className="size-3.5" />
                    ) : (
                      <Check aria-hidden="true" className="size-3.5 text-success" />
                    )}
                    {person.display_name || person.username || person.slug}
                    {outcome && <>{" "}<span className="text-muted-foreground">· {outcome}</span></>}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {touchingPlex && (
        <details className="group border-t px-4 py-3 text-sm text-muted-foreground sm:px-6">
          <summary className="flex cursor-pointer list-none items-center gap-2 rounded-sm hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
            <Info aria-hidden="true" className="size-3.5" />
            Why is this slow?
            <ChevronRight aria-hidden="true" className="ml-auto size-3.5 transition-transform group-open:rotate-90 motion-reduce:transition-none" />
          </summary>
          <p className="max-w-3xl pl-5 pt-2 leading-relaxed">
            Plex removes titles from a collection one at a time. On a large TV library, removing several titles can take a few minutes. Unchanged rows skip that work.
          </p>
        </details>
      )}
    </section>
  );
}
