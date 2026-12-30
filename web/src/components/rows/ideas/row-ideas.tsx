import { Loader2 } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { AgentSteps } from "@/components/rows/agent/agent-result";
import { TitlePoster } from "@/components/title-poster";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { plural, timeAgo } from "@/lib/format";
import { useCollections, useSettings } from "@/lib/queries";
import { runCost, tryNote } from "@/lib/rows/agent";
import { ideaRow, ideaSummary, useFindRowIdeas, useRowIdeas } from "@/lib/rows/ideas";
import { usesPlan } from "@/lib/rows/sources";
import type { AgentStatus, RowIdea } from "@/lib/types";

/** Rows the owner's AI suggests from what Shortlist counted about this server. For an owner with an AI connected. */
export function RowIdeas({ status }: { status: AgentStatus }) {
  const heading = useId();
  const found = useRowIdeas();
  const settings = useSettings();
  const onPlan = settings.data !== undefined && usesPlan(settings.data);
  const find = useFindRowIdeas();
  const run = found.data?.run ?? null;
  const ideas = found.data?.ideas ?? [];
  const running = find.isPending || run?.status === "running";
  const failed = run && run.status !== "running" && run.status !== "ok" ? (run.error ?? "No ideas were found. Try again.") : "";

  return (
    <section aria-labelledby={heading} className="space-y-4 rounded-xl border bg-card p-4 shadow-elevated sm:p-6">
      <div className="flex flex-col items-start gap-3 sm:flex-row sm:justify-between sm:gap-6">
        <div className="min-w-0 max-w-prose space-y-1">
          <h2 id={heading} className="text-lg font-semibold">
            Ideas from your AI
          </h2>
          <p className="text-sm">
            It looks at your libraries and what people here watch, and suggests rows you may not have thought of.
          </p>
          <p className="text-sm text-muted-foreground">
            It gets counts and titles, never anyone’s name. {tryNote(onPlan)}
            {!onPlan && " One search uses about 100,000 tokens."}
          </p>
        </div>
        <Button
          variant={ideas.length > 0 ? "outline" : "default"}
          className="shrink-0"
          loading={running}
          disabled={!status.library_indexed || found.isPending}
          onClick={() => find.mutate()}
        >
          {ideas.length > 0 ? "Find new ideas" : "Find ideas"}
        </Button>
      </div>
      {!status.library_indexed && (
        <p className="text-sm text-warning">
          Shortlist hasn’t read your libraries yet. Press Check now on the{" "}
          <Link to="/library" className="underline underline-offset-2">
            Library page
          </Link>{" "}
          first.
        </p>
      )}
      <p role="status" className="sr-only">
        {running ? "Looking for ideas" : run?.status === "ok" ? `Found ${plural(ideas.length, "idea")}` : ""}
      </p>
      {find.isError && !running && <MutationAlert error={find.error} fallback="Couldn’t start it. Try again." />}
      {found.isError && <ErrorState compact error={found.error} onRetry={() => void found.refetch()} />}
      {found.isPending && <Skeleton className="h-24 w-full" />}
      {running ? (
        <div className="space-y-2">
          <p className="flex items-center gap-3 text-sm font-medium">
            <Loader2 aria-hidden="true" className="size-4 shrink-0 text-muted-foreground motion-safe:animate-spin" />
            Looking for ideas. This takes a minute or two.
          </p>
          {run?.status === "running" && <AgentSteps steps={run.steps} />}
        </div>
      ) : (
        <>
          {failed && !find.isError && (
            <p role="alert" className="text-sm text-destructive-text">
              {failed}
            </p>
          )}
          {ideas.length > 0 && (
            <>
              <ul aria-label="Ideas" className="grid gap-4 xl:grid-cols-2">
                {ideas.map((idea) => (
                  <Idea key={idea.name} idea={idea} status={status} />
                ))}
              </ul>
              <p className="text-sm text-muted-foreground">
                Found {timeAgo(found.data?.found_at ?? null)}.{run?.status === "ok" && ` It took ${runCost(run)}.`}
              </p>
            </>
          )}
        </>
      )}
    </section>
  );
}

function Idea({ idea, status }: { idea: RowIdea; status: AgentStatus }) {
  const heading = useId();
  const collections = useCollections();
  const made = collections.data?.find((row) => row.name === idea.name || row.name_template === idea.name);
  const { to, state } = ideaRow(idea, status);
  return (
    <li aria-labelledby={heading} className="flex min-w-0 flex-col gap-3 rounded-lg border bg-elevated p-4">
      <div className="space-y-1 [overflow-wrap:anywhere]">
        <h3 id={heading} className="font-semibold">
          {idea.name}
        </h3>
        <p className="text-sm text-muted-foreground">{ideaSummary(idea)}</p>
      </div>
      <p className="text-sm [overflow-wrap:anywhere]">{idea.why}</p>
      <ul aria-label={`Titles for ${idea.name}`} className="grid grid-cols-4 gap-1.5 sm:grid-cols-8 sm:gap-2">
        {idea.titles.map((title) => (
          <li key={`${title.media}/${title.tmdb_id}`} className="min-w-0">
            <TitlePoster ratingKey={title.rating_key} className="aspect-[2/3] h-auto w-full sm:h-auto sm:w-full" />
            <span className="sr-only">
              {title.title}
              {title.year ? ` (${title.year})` : ""}
            </span>
          </li>
        ))}
      </ul>
      <details className="text-sm">
        <summary className="w-fit cursor-pointer rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          What Shortlist counted
        </summary>
        <ul className="mt-1 space-y-1 text-muted-foreground [overflow-wrap:anywhere]">
          {idea.facts.map((fact) => (
            <li key={fact}>{fact}</li>
          ))}
        </ul>
      </details>
      <div className="mt-auto pt-1">
        {made ? (
          <Button variant="ghost" size="sm" asChild>
            <Link to={`/rows/${made.id}`}>You have this row</Link>
          </Button>
        ) : (
          <Button variant="outline" size="sm" asChild>
            <Link to={to} state={state} aria-describedby={heading}>
              Set up this row
            </Link>
          </Button>
        )}
      </div>
    </li>
  );
}

/** The same place without an AI: what connecting one adds here. */
export function RowIdeasOffer({ to }: { to: string }) {
  return (
    <p className="rounded-xl border bg-card p-4 text-sm">
      Want ideas made for your server?{" "}
      <Link to={to} className="underline underline-offset-2">
        Connect an AI
      </Link>{" "}
      and it suggests rows from what people here watch.
    </p>
  );
}
