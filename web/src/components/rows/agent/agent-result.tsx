import type { ReactNode } from "react";

import { TitlePoster } from "@/components/title-poster";
import { plural } from "@/lib/format";
import { runCost, stepWords } from "@/lib/rows/agent";
import type { AgentRun, AgentStep } from "@/lib/types";

/** A list's titles with why each is there. */
function AgentPicks({ picks }: { picks: AgentRun["picks"] }) {
  return (
    <ul aria-label="Titles" className="grid grid-cols-[repeat(auto-fill,minmax(5.5rem,1fr))] gap-3">
      {picks.map((pick) => (
        <li key={`${pick.media}/${pick.tmdb_id}`} className="min-w-0 space-y-1 [overflow-wrap:anywhere]">
          <TitlePoster ratingKey={pick.rating_key} className="aspect-[2/3] h-auto w-full sm:h-auto sm:w-full" />
          <p className="text-sm font-medium leading-snug">
            {pick.title}
            {pick.year ? ` (${pick.year})` : ""}
          </p>
          <p className="text-xs text-muted-foreground">{pick.reason}</p>
        </li>
      ))}
    </ul>
  );
}

/** Titles the AI named that no library holds. */
function MissingTitles({ missing }: { missing: AgentRun["missing"] }) {
  return (
    <div className="space-y-1">
      <h4 className="text-sm font-semibold">Titles to ask for</h4>
      <ul aria-label="Titles to ask for" className="space-y-2 text-sm [overflow-wrap:anywhere]">
        {missing.map((title) => (
          <li key={`${title.media}/${title.tmdb_id}`}>
            <span className="block">
              {title.title}
              {title.year ? ` (${title.year})` : ""}
            </span>
            <span className="block text-muted-foreground">{title.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Why there is no list, what was looked up before it stopped and what that cost. */
export function AgentFailure({
  run,
  message,
  level = 4,
  lookedUp,
}: {
  run: AgentRun;
  message: string;
  level?: 2 | 4;
  /** Shown in place of the plain list of look-ups. */
  lookedUp?: ReactNode;
}) {
  const Heading = `h${level}` as const;
  return (
    <div className="space-y-4">
      <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm">
        {message}
      </p>
      {lookedUp}
      {!lookedUp && run.steps.length > 0 && (
        <div className="space-y-1">
          <Heading className="text-sm font-semibold">What it looked up</Heading>
          <AgentSteps steps={run.steps} />
        </div>
      )}
      <p className="text-sm text-muted-foreground">{runCost(run)}</p>
    </div>
  );
}

/** What a look-up found, behind its count. */
export function Found({ names, detail, total }: { names: string[]; detail: string; total: number }) {
  if (names.length === 0) return <span className="block text-muted-foreground">{detail}</span>;
  return (
    <details>
      <summary className="w-fit cursor-pointer rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {detail}
      </summary>
      <ul className="mt-1 gap-x-8 pb-1 sm:columns-2 xl:columns-3">
        {names.map((name, index) => (
          <li key={index} className="break-inside-avoid">
            {name}
          </li>
        ))}
        {total > names.length && <li className="text-muted-foreground">and {plural(total - names.length, "more", "more")}</li>}
      </ul>
    </details>
  );
}

/** What was looked up, in order. Each opens to what it found. */
export function AgentSteps({ steps }: { steps: AgentStep[] }) {
  return (
    <ol className="divide-y">
      {steps.map((step, index) => {
        const { title, detail } = stepWords(step);
        return (
          <li key={index} className="flex gap-4 py-2 text-sm">
            <span aria-hidden="true" className="w-4 shrink-0 tabular-nums text-muted-foreground">
              {index + 1}
            </span>
            <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
              <span className="block">{title}</span>
              <Found names={step.names ?? []} detail={detail} total={step.found} />
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/** A finished list: its name and idea, the titles, and what was looked up. `level` is its heading's, `heading` takes
 *  the place of the name the AI gave it, and `lookedUp` that of the plain list of look-ups. */
export function AgentList({
  run,
  heading = run.name,
  level = 4,
  action,
  lookedUp,
}: {
  run: AgentRun;
  heading?: string;
  level?: 2 | 4;
  action?: ReactNode;
  lookedUp?: ReactNode;
}) {
  const Heading = `h${level}` as const;
  const Subheading = level === 2 ? "h3" : "h4";
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3 sm:flex-nowrap">
        <div className="min-w-0 space-y-1">
          <Heading className="text-lg font-semibold [overflow-wrap:anywhere]">{heading}</Heading>
          {run.idea && <p className="text-sm text-muted-foreground">{run.idea}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      <AgentPicks picks={run.picks} />
      {run.missing.length > 0 && <MissingTitles missing={run.missing} />}
      {lookedUp}
      {!lookedUp && run.steps.length > 0 && (
        <div className="space-y-1">
          <Subheading className="text-sm font-semibold">What it looked up</Subheading>
          <AgentSteps steps={run.steps} />
        </div>
      )}
    </div>
  );
}
