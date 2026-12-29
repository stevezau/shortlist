import { Clock, Heart, Library, Loader2, type LucideIcon, Search, Shapes, TrendingUp, Users, Wrench } from "lucide-react";
import type { ReactNode } from "react";

import { Found } from "@/components/rows/agent/agent-result";
import { TitlePoster } from "@/components/title-poster";
import { plural } from "@/lib/format";
import { lookUps, stepWords } from "@/lib/rows/agent";
import type { AgentStep } from "@/lib/types";

/** The posters shown for a look-up. The rest are counted. */
const POSTERS = 6;

const TOOLS: Record<string, { icon: LucideIcon; did: string }> = {
  search_library: { icon: Library, did: "Searched your library" },
  trending: { icon: TrendingUp, did: "Looked at what’s trending" },
  web_search: { icon: Search, did: "Searched the web" },
  check_titles: { icon: Library, did: "Checked titles by name" },
  popular_here: { icon: Users, did: "Looked at what people here watch" },
  similar_titles: { icon: Shapes, did: "Looked for similar titles" },
  their_watchlist: { icon: Heart, did: "Read their Watchlist" },
  person_taste: { icon: Clock, did: "Read what they watched" },
};

/** What an AI did, step by step: what it asked for and what came back. While it works, the last line says what it is
 *  doing now. */
export function AgentTimeline({ steps, working = false }: { steps: AgentStep[]; working?: boolean }) {
  const done = lookUps(steps);
  const seen = done.at(-1)?.seen ?? 0;
  return (
    <ol className="space-y-6">
      {done.map((step, index) => (
        <Look key={index} step={step} last={!working && index === done.length - 1} />
      ))}
      {working && (
        <Line icon={Loader2} spinning last>
          <p className="font-medium">
            {done.length === 0 ? "Reading your request" : seen > 0 ? `Choosing from ${plural(seen, "title")}` : "Thinking about what it found"}
          </p>
          <p className="text-muted-foreground">
            {done.length === 0
              ? "Next: what it looks up."
              : "It may look up more first. Then: your list, with a reason for each title."}
          </p>
        </Line>
      )}
    </ol>
  );
}

function Line({
  icon: Icon,
  spinning = false,
  last,
  children,
}: {
  icon: LucideIcon;
  spinning?: boolean;
  last: boolean;
  children: ReactNode;
}) {
  return (
    <li className="relative flex gap-3 text-sm sm:gap-4">
      {/* The line down to the next step. */}
      {!last && <span aria-hidden="true" className="absolute -bottom-6 left-4 top-8 w-px bg-border" />}
      <span
        aria-hidden="true"
        className="flex size-8 shrink-0 items-center justify-center rounded-full border bg-card text-muted-foreground"
      >
        <Icon className={spinning ? "size-4 motion-safe:animate-spin" : "size-4"} />
      </span>
      <div className="min-w-0 flex-1 space-y-2 pt-1.5 [overflow-wrap:anywhere]">{children}</div>
    </li>
  );
}

function Look({ step, last }: { step: AgentStep; last: boolean }) {
  const { icon, did } = TOOLS[step.tool] ?? { icon: Wrench, did: step.tool };
  // A run from before its parts were kept has the whole request in one piece.
  const terms = step.terms?.length ? step.terms : [step.asked, step.order ?? ""].filter(Boolean);
  const keys = (step.keys ?? []).slice(0, POSTERS);
  const more = step.found - keys.length;
  return (
    <Line icon={icon} last={last}>
      <p className="font-medium">{did}</p>
      <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[5.5rem_minmax(0,1fr)] sm:gap-y-2">
        {terms.length > 0 && (
          <>
            <dt className="text-muted-foreground">Asked for</dt>
            <dd>
              <ul className="flex flex-wrap gap-1.5">
                {terms.map((term, index) => (
                  <li key={index} className="rounded-full bg-muted px-2.5 py-0.5">
                    {term}
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        <dt className="mt-1 text-muted-foreground sm:mt-0">Got back</dt>
        <dd className="space-y-2">
          <Found names={step.names ?? []} detail={stepWords(step).detail} total={step.found} />
          {keys.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {keys.map((key) => (
                <TitlePoster key={key} ratingKey={key} className="h-[54px] w-9 sm:h-[72px] sm:w-12" />
              ))}
              {more > 0 && <span className="pl-1 text-muted-foreground">+{more}</span>}
            </div>
          )}
        </dd>
      </dl>
    </Line>
  );
}
