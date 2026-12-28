import { Loader2, Sparkles } from "lucide-react";
import { useId, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState, QueryBoundary } from "@/components/query-boundary";
import { AgentList, AgentSteps } from "@/components/rows/agent/agent-result";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { plural } from "@/lib/format";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { personName } from "@/lib/people/user-names";
import { useUsers } from "@/lib/queries";
import {
  AGENT_PROMPT_MAX,
  AGENT_PROMPT_MIN,
  agentScopePatch,
  type AgentTool,
  aiAccess,
  needsApiKey,
  runCost,
  toolAvailable,
  tryNote,
  useAgentStatus,
  useAgentTry,
} from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import type { AgentRun, AgentStatus, User } from "@/lib/types";

const TOOLS: AgentTool[] = ["trending", "web", "similar", "popular", "watchlist"];
/** Roomier than a row's own limits: nobody is waiting at night, and a request here can be about anything. */
const LIMITS = { max_steps: 14, max_tokens: 250_000 };

const YEAR = new Date().getFullYear();
const FOR_ANYONE = [
  "What people are talking about right now",
  "Films from the last year rated above 7",
  "Short, funny films for a weeknight",
];
const FOR_ONE = [
  `New films from ${YEAR - 2} to ${YEAR} they would like`,
  "Something like what they watched this week",
  "Good titles they have probably missed",
];

/** Why nothing can be asked for now, or null. */
function blocked(status: AgentStatus, person: User | undefined): string | null {
  if (person && needsApiKey(status, "person")) {
    return "Picking for one person needs an API key. Your ChatGPT plan can pick for anyone.";
  }
  if (!status.library_indexed) return "Shortlist hasn’t read your libraries yet. Press Check now first.";
  return null;
}

/** Ask for titles in your own words, watch what the AI looks up, and turn the answer into a row. */
export function LetAiPick() {
  const status = useAgentStatus();
  return (
    <QueryBoundary query={status} skeleton={<Skeleton className="h-48 w-full" />}>
      {(ready) =>
        aiAccess(ready) === "none" ? (
          <EmptyState
            icon={Sparkles}
            title="Connect an AI to use this"
            hint="Say what you want, such as “films from the last year rated above 7”, and it picks titles from your library."
            action={
              <Button asChild variant="outline">
                <Link to={CONNECTIONS_SETTINGS}>Open Settings</Link>
              </Button>
            }
          />
        ) : (
          <Picker status={ready} />
        )
      }
    </QueryBoundary>
  );
}

/** The request, who it is for and the list made live in the address, so Back and a reload keep them. */
function Picker({ status }: { status: AgentStatus }) {
  const [params, setParams] = useSearchParams();
  const { state } = useLocation();
  const navigate = useNavigate();
  const users = (useUsers().data ?? []).filter((user) => user.enabled);
  const person = users.find((user) => String(user.id) === params.get("for"));
  const chosen = params.get("media");
  const media: Media = chosen === "movie" || chosen === "show" ? chosen : "both";
  const [text, setText] = useState(params.get("ask") ?? "");
  const change = (values: Record<string, string | null>) =>
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        for (const [key, value] of Object.entries(values)) {
          if (value) out.set(key, value);
          else out.delete(key);
        }
        return out;
      },
      { replace: true, state },
    );
  const request = text.trim();
  const { start, run, running, tried, runFailed, go, clear } = useAgentTry(Number(params.get("run")) || null, (id) =>
    change({ ask: request, run: String(id) }),
  );
  const box = useId();
  const who = useId();
  const scope = person ? "person" : "everyone";
  const reason = blocked(status, person);
  const short = request.length > 0 && request.length < AGENT_PROMPT_MIN;
  const patch = agentScopePatch(scope, TOOLS.filter((tool) => toolAvailable(tool, status)));

  const ask = () =>
    go({ prompt: request, scope, tools: patch.agent_tools, media, user_id: person?.id ?? null, watched_pct: 0, ...LIMITS });
  const makeRow = () =>
    void navigate("/rows/new/full?template=ai-agent", {
      state: {
        ...patch,
        agent_prompt: params.get("ask") || request,
        media,
        ...(person ? { audience: "subset", audience_user_ids: [person.id] } : {}),
      },
    });

  return (
    <div className="space-y-6">
      <p className="text-sm text-muted-foreground">
        An AI looks through your library and picks titles for you, with a reason for each.
      </p>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          ask();
        }}
      >
        <div className="space-y-2">
          <Label htmlFor={box}>What are you looking for?</Label>
          <Textarea
            id={box}
            rows={2}
            maxLength={AGENT_PROMPT_MAX}
            value={text}
            className="min-h-16 bg-card text-base"
            onChange={(event) => setText(event.target.value)}
          />
          {!running && !tried && (
            <ul aria-label="Examples" className="flex flex-wrap gap-2">
              {(person ? FOR_ONE : FOR_ANYONE).map((example) => (
                <li key={example} className="min-w-0">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-auto min-h-8 whitespace-normal text-left font-normal"
                    onClick={() => setText(example)}
                  >
                    {example}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-x-6 gap-y-4">
          <div className="flex items-center gap-3">
            <Label htmlFor={who}>Pick for</Label>
            <Select
              id={who}
              className="w-48 sm:w-56"
              value={person?.id ?? ""}
              disabled={running}
              onChange={(event) => {
                clear();
                change({ for: event.target.value || null, run: null });
              }}
            >
              <option value="">Anyone</option>
              {users.map((user) => (
                <option key={user.id} value={user.id}>
                  {personName(user)}
                </option>
              ))}
            </Select>
          </div>
          <Segmented
            ariaLabel="Films or shows"
            joined
            value={media}
            options={MEDIA_OPTIONS}
            onChange={(next) => change({ media: next === "both" ? null : next })}
          />
          <Button type="submit" loading={running} disabled={reason !== null || request.length < AGENT_PROMPT_MIN}>
            Find titles
          </Button>
        </div>
        {reason ? (
          <p className="text-sm text-warning">{reason}</p>
        ) : short ? (
          <p className="text-sm text-warning">Say a little more, such as a mood, a genre or a year.</p>
        ) : (
          <p className="text-sm text-muted-foreground">
            {person && `The AI reads what ${personName(person)} watched and leaves those titles out. `}
            {tryNote(status, person !== undefined)}
          </p>
        )}
      </form>
      <p role="status" className="sr-only">
        {running ? "Looking for titles" : tried?.status === "ok" ? `Found ${plural(tried.picks.length, "title")}` : ""}
      </p>
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start it. Try again." />}
      {runFailed && <ErrorState error={run.error} onRetry={() => void run.refetch()} />}
      {running && (
        <section className="space-y-2" aria-labelledby={`${box}-doing`}>
          <h2 id={`${box}-doing`} className="flex items-center gap-3 text-lg font-semibold">
            <Loader2 aria-hidden="true" className="size-5 shrink-0 text-muted-foreground motion-safe:animate-spin" />
            Looking for titles
          </h2>
          <p className="text-sm text-muted-foreground">This takes about a minute. Each step shows here as it happens.</p>
          {run.data && <AgentSteps steps={run.data.steps} />}
        </section>
      )}
      {tried && <Answer run={tried} onMakeRow={makeRow} />}
    </div>
  );
}

function Answer({ run, onMakeRow }: { run: AgentRun; onMakeRow: () => void }) {
  if (run.status === "ok") {
    return (
      <div className="space-y-4">
        <AgentList
          run={run}
          level={2}
          action={
            <div className="space-y-1 sm:text-right">
              <Button type="button" variant="outline" onClick={onMakeRow}>
                Make an AI row from this
              </Button>
              <p className="text-xs text-muted-foreground">An AI row asks again each week, so its titles change.</p>
            </div>
          }
        />
        <p className="text-sm text-muted-foreground">{runCost(run)}</p>
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm">
        {run.status === "capped"
          ? "The AI looked at a lot and ran out of room before choosing. Ask for something narrower."
          : (run.error ?? "Nothing was picked. Try again.")}
      </p>
      {run.steps.length > 0 && (
        <section className="space-y-1">
          <h2 className="text-base font-semibold">What it looked up</h2>
          <AgentSteps steps={run.steps} />
        </section>
      )}
    </div>
  );
}
