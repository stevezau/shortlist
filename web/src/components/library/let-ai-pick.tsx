import { ChevronRight, Sparkles } from "lucide-react";
import { useId, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState, QueryBoundary } from "@/components/query-boundary";
import { AgentFailure, AgentList } from "@/components/rows/agent/agent-result";
import { AgentTimeline } from "@/components/rows/agent/agent-timeline";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { formatDuration, plural } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { personName } from "@/lib/people/user-names";
import { useUsers } from "@/lib/queries";
import {
  AGENT_PROMPT_MAX,
  AGENT_PROMPT_MIN,
  agentScopePatch,
  type AgentTool,
  aiAccess,
  lookUps,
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
/** Roomier than a new row's: a request here can be about anything. A row made from the answer keeps them. */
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
function blocked(status: AgentStatus, person: User | undefined, gone: boolean): string | null {
  if (gone) return "The person this was for is turned off or gone. Choose who to pick for.";
  if (person && needsApiKey(status, "person")) {
    return "Picking for one person needs an API key, OpenRouter or your own AI server. Your AI plan can pick for anyone.";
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

/** The request, who it is for and the answer live in the address, so another page and a reload keep them. */
function Picker({ status }: { status: AgentStatus }) {
  const [params, setParams] = useSearchParams();
  const { state } = useLocation();
  const navigate = useNavigate();
  const everyone = useUsers();
  const users = (everyone.data ?? []).filter((user) => user.enabled);
  const wanted = params.get("for");
  const person = users.find((user) => String(user.id) === wanted);
  // Never picked for anyone instead: that is another request, and it costs money.
  const unknown = wanted !== null && person === undefined;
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
  const reason = blocked(status, person, unknown && everyone.data !== undefined);
  const lost = run.error instanceof ApiError && run.error.status === 404;
  const short = request.length > 0 && request.length < AGENT_PROMPT_MIN;
  const tools = TOOLS.filter((tool) => toolAvailable(tool, status));

  const ask = () =>
    go({ prompt: request, scope, tools: agentScopePatch(scope, tools).agent_tools, media, user_id: person?.id ?? null, watched_pct: 0, ...LIMITS });
  // Who the answer was made for, not who the address names: a list for one person never becomes a row for everyone.
  const madeFor = tried?.user_id ?? null;
  const makeRow = () =>
    void navigate("/rows/new/full?template=ai-agent", {
      state: {
        ...agentScopePatch(madeFor === null ? "everyone" : "person", tools),
        agent_prompt: params.get("ask") || request,
        agent_max_steps: LIMITS.max_steps,
        agent_max_tokens: LIMITS.max_tokens,
        media,
        ...(madeFor === null ? {} : { audience: "subset", audience_user_ids: [madeFor], watched_pct: 0 }),
      },
    });

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h2 className="text-lg font-semibold">Try out your AI</h2>
        <p className="max-w-3xl text-sm text-muted-foreground">
          A place to experiment. Ask for anything and watch how the AI finds it. Nothing goes on Plex. Like the answer?
          Turn it into a row.
        </p>
      </div>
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
            // Kept for coming back, but never put in place of the request an answer was for.
            onBlur={() => !running && !params.has("run") && change({ ask: request })}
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
                    onClick={() => {
                      setText(example);
                      change({ ask: example });
                    }}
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
              value={wanted ?? ""}
              disabled={running}
              onChange={(event) => {
                clear();
                change({ for: event.target.value || null, run: null });
              }}
            >
              <option value="">Anyone</option>
              {unknown && <option value={wanted}>{everyone.data ? "Someone turned off or gone" : "Loading"}</option>}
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
            options={MEDIA_OPTIONS.map((option) => ({ ...option, disabled: running }))}
            onChange={(next) => {
              clear();
              change({ media: next === "both" ? null : next, run: null });
            }}
          />
          <Button type="submit" loading={running} disabled={reason !== null || unknown || request.length < AGENT_PROMPT_MIN}>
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
        {running
          ? `Looking for titles. ${plural(lookUps(run.data?.steps ?? []).length, "look-up")} so far`
          : tried?.status === "ok" ? `Found ${plural(tried.picks.length, "title")}` : ""}
      </p>
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start it. Try again." />}
      {wanted !== null && everyone.isError && (
        <ErrorState compact error={everyone.error} onRetry={() => void everyone.refetch()} />
      )}
      {lost && <p className="text-sm text-muted-foreground">That answer is no longer kept. Click Find titles to ask again.</p>}
      {runFailed && !lost && <ErrorState error={run.error} onRetry={() => void run.refetch()} />}
      {running && <Working request={params.get("ask") || request} run={run.data} />}
      {tried && <Answer run={tried} onMakeRow={madeFor === null || users.some((user) => user.id === madeFor) ? makeRow : undefined} />}
    </div>
  );
}

/** The request with how long it has taken, and each look-up as it happens. */
function Working({ request, run }: { request: string; run: AgentRun | undefined }) {
  const now = useLiveClock(true);
  const looked = lookUps(run?.steps ?? []).length;
  const ms = run ? Math.max(0, now - Date.parse(run.started_at)) : 0;
  return (
    <section className="space-y-5 rounded-xl border bg-card p-4 sm:p-5" aria-labelledby="ai-working">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 border-b pb-4">
        <h2 id="ai-working" className="sr-only">
          Looking for titles
        </h2>
        <p className="min-w-0 font-medium [overflow-wrap:anywhere]">{request}</p>
        <p className="shrink-0 text-sm tabular-nums text-muted-foreground">
          {formatDuration(ms, "words")}, {plural(looked, "look-up")}
        </p>
      </div>
      <AgentTimeline steps={run?.steps ?? []} working />
      <p className="text-sm text-muted-foreground">This can take a minute or two.</p>
    </section>
  );
}

/** The look-ups of a finished run, folded away under its list. */
function HowItGotHere({ run, open = false }: { run: AgentRun; open?: boolean }) {
  const looked = lookUps(run.steps).length;
  if (looked === 0) return null;
  return (
    <details open={open} className="group rounded-xl border bg-card">
      <summary className="flex cursor-pointer list-none items-center gap-3 rounded-xl p-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90 motion-reduce:transition-none"
        />
        <span className="font-medium">How it got here</span>
        <span className="text-muted-foreground">{plural(looked, "look-up")}</span>
      </summary>
      <div className="border-t p-4">
        <AgentTimeline steps={run.steps} />
      </div>
    </details>
  );
}

function Answer({ run, onMakeRow }: { run: AgentRun; onMakeRow?: () => void }) {
  if (run.status === "ok") {
    return (
      <div className="space-y-4">
        <AgentList
          run={run}
          level={2}
          lookedUp={<HowItGotHere run={run} />}
          action={
            onMakeRow && (
              <div className="space-y-1 sm:text-right">
                <Button type="button" variant="outline" onClick={onMakeRow}>
                  Make an AI row from this
                </Button>
                <p className="text-xs text-muted-foreground">An AI row asks again each week, so its titles change.</p>
              </div>
            )
          }
        />
        <p className="text-sm text-muted-foreground">{runCost(run)}</p>
      </div>
    );
  }
  return (
    <AgentFailure
      run={run}
      level={2}
      // Open: with no list, what it tried is all there is to see.
      lookedUp={<HowItGotHere run={run} open />}
      message={
        run.status === "capped"
          ? "The AI looked at a lot and ran out of room before choosing. Ask for something narrower."
          : (run.error ?? "Nothing was picked. Try again.")
      }
    />
  );
}
