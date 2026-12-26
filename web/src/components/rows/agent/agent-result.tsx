import { TitlePoster } from "@/components/title-poster";
import { stepWords } from "@/lib/rows/agent";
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

/** What was looked up, in order. */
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
            <span className="min-w-0 [overflow-wrap:anywhere]">
              <span className="block">{title}</span>
              <span className="block text-muted-foreground">{detail}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/** A finished list: its name and idea, the titles, and what was looked up. */
export function AgentList({ run }: { run: AgentRun }) {
  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <h4 className="text-lg font-semibold [overflow-wrap:anywhere]">{run.name}</h4>
        {run.idea && <p className="text-sm text-muted-foreground">{run.idea}</p>}
      </div>
      <AgentPicks picks={run.picks} />
      {run.missing.length > 0 && <MissingTitles missing={run.missing} />}
      {run.steps.length > 0 && (
        <div className="space-y-1">
          <h4 className="text-sm font-semibold">What it looked up</h4>
          <AgentSteps steps={run.steps} />
        </div>
      )}
    </div>
  );
}
