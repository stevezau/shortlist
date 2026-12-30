import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/lib/api";
import { formatDuration, plural } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import type { KindChange } from "@/lib/rows/row-kinds";
import { AGENT_STARTER_PROMPT } from "@/lib/rows/row-templates";
import type { AgentRun, AgentStatus, AgentStep, AgentTryInput, Collection, CollectionInput } from "@/lib/types";

/** The API's limits on what a row is asked to do and what one list may cost. */
export const AGENT_PROMPT_MIN = 10;
export const AGENT_PROMPT_MAX = 2000;
export const AGENT_STEPS = { min: 4, max: 30 };
export const AGENT_SEARCHES = { min: 1, max: 20 };
/** How many of a person's newest watched titles the AI can be given. */
export const AGENT_HISTORY = [20, 50, 100, 200];
export const AGENT_TOKENS = { min: 20_000, max: 500_000 };
export const AGENT_CHANGE_MAX = 300;
/** Days between a row's new lists. */
export const AGENT_DAYS = { min: 1, max: 90 };
export const AGENT_DEFAULT_DAYS = 7;

/** How often a list being made is asked about. */
const POLL_MS = 2000;

export type AgentTool = NonNullable<CollectionInput["agent_tools"]>[number];

/** What AI lists can run on: an API key, only an AI plan, or nothing. */
export function aiAccess(status: Pick<AgentStatus, "ai_ready" | "plan_ready">): "none" | "plan" | "key" {
  if (status.ai_ready) return "key";
  return status.plan_ready ? "plan" : "none";
}

/** An AI plan only makes a list everyone shares, so a list for each person then needs an API key. */
export function needsApiKey(
  status: Pick<AgentStatus, "ai_ready" | "plan_ready">,
  scope: CollectionInput["agent_scope"],
): boolean {
  return scope === "person" && aiAccess(status) === "plan";
}

interface ExampleRequest {
  group: "Simple" | "Detailed";
  /** The request, which is also what the button says. */
  prompt: string;
  scope: CollectionInput["agent_scope"];
  /** A tool the request is nothing without: the example is offered only where it works. */
  needs?: AgentTool;
}

/** A list the AI writes once and the row keeps. It has no look-ups or schedule to set. */
export interface KeptExample extends ExampleRequest {
  cadence: "kept";
}

/** A new list every `days`, with the settings that suit the request. */
export interface NewListExample extends ExampleRequest {
  cadence: "new";
  tools: AgentTool[];
  days: number;
  history: number;
  askMissing: boolean;
}

/** A ready request. */
export type AgentExample = KeptExample | NewListExample;

function kept(prompt: string): KeptExample {
  return { group: "Simple", prompt, cadence: "kept", scope: "person" };
}

export const AGENT_EXAMPLES: readonly AgentExample[] = [
  kept("Heist films"),
  kept("Feel-good comedies under 2 hours"),
  {
    group: "Simple",
    prompt: "What people are talking about right now that we already have",
    cadence: "new",
    scope: "everyone",
    tools: ["trending", "web"],
    days: 1,
    history: 50,
    askMissing: false,
  },
  {
    group: "Simple",
    prompt: "Films and shows this person would enjoy tonight",
    cadence: "new",
    scope: "person",
    tools: ["similar", "popular"],
    days: 1,
    history: 100,
    askMissing: false,
  },
  {
    group: "Detailed",
    prompt:
      "Adventure and comedy from the 80s and 90s for a family night. Nothing scary, nothing over 2 hours, and at most two from the same series.",
    cadence: "new",
    scope: "everyone",
    tools: ["similar"],
    days: 7,
    history: 50,
    askMissing: false,
  },
  {
    group: "Detailed",
    prompt:
      "Look up this week’s film news, pick one director or actor in it, and build the row from their work. Choose someone different each time.",
    cadence: "new",
    scope: "everyone",
    tools: ["web"],
    days: 3,
    history: 50,
    askMissing: false,
    needs: "web",
  },
  {
    group: "Detailed",
    prompt:
      "Start from what this person finished lately. Skip the famous titles and find well-rated ones they have probably never noticed.",
    cadence: "new",
    scope: "person",
    tools: ["similar"],
    days: 7,
    history: 200,
    askMissing: false,
  },
  {
    group: "Detailed",
    prompt: "Start from this person’s Watchlist and add titles like the ones on it.",
    cadence: "new",
    scope: "person",
    tools: ["watchlist", "similar"],
    days: 7,
    history: 50,
    askMissing: false,
  },
  {
    group: "Detailed",
    prompt: "Films and shows people are talking about right now. Name the good ones we don’t have yet.",
    cadence: "new",
    scope: "everyone",
    tools: ["trending", "web"],
    days: 7,
    history: 50,
    askMissing: true,
  },
];

/** What an example sets, in one line. */
export function exampleLine(example: AgentExample): string {
  if (example.cadence === "kept") return "One list, kept";
  const who = example.scope === "person" ? "A list for each person" : "Same list for everyone";
  const every = example.days === 1 ? "day" : example.days === 7 ? "week" : `${example.days} days`;
  return `${who}, new every ${every}${example.askMissing ? ", and titles to ask for" : ""}`;
}

/** Whether the request is the owner's own: neither an example's nor the one a new row starts with. */
export function isOwnWords(request: string): boolean {
  const words = request.trim();
  if (words === "" || words === AGENT_STARTER_PROMPT) return false;
  return !AGENT_EXAMPLES.some((example) => example.prompt === words);
}

/** What using an example would replace, or null when nothing of the owner's is lost.
 *  `scopeChange` is what changing who a saved row's list is for would also do. */
export function exampleReplaces(request: string, scopeChange: string[] = []): string | null {
  if (scopeChange.length === 0 && !isOwnWords(request)) return null;
  return ["It replaces your request and the settings that go with it.", ...scopeChange].join(" ");
}

/** Whether this install has what a tool needs. */
export function toolAvailable(tool: AgentTool, status: AgentStatus): boolean {
  switch (tool) {
    // Similar titles are TMDB's suggestions, so both need the key.
    case "trending":
    case "similar":
      return status.trending_available;
    case "web":
      return status.web_search_available;
    case "popular":
      return status.popular_available;
    case "watchlist":
      return true;
  }
}

/** The examples this install can carry out. An AI plan alone makes no new list for each person. */
export function offeredExamples(status: AgentStatus): AgentExample[] {
  return AGENT_EXAMPLES.filter(
    (example) =>
      (status.requests_on || !(example.cadence === "new" && example.askMissing)) &&
      (!example.needs || toolAvailable(example.needs, status)) &&
      !(example.cadence === "new" && needsApiKey(status, example.scope)),
  );
}

/** Everything an example with new lists fills in. */
export function agentExamplePatch(example: NewListExample, status: AgentStatus): Partial<CollectionInput> {
  const tools = example.tools.filter((tool) => toolAvailable(tool, status));
  return {
    agent_prompt: example.prompt,
    theme_days: example.days,
    agent_history: example.history,
    agent_ask_missing: example.askMissing,
    ...agentScopePatch(example.scope, tools),
  };
}

/** About what a month of lists costs, from the last one, to the nearest thousand tokens. */
export function monthlyTokens(tokens: number, days: number, lists: number): number {
  return Math.round((tokens * 30 * lists) / days / 1000) * 1000;
}

export const agentKeys = {
  status: queryKeys.agentStatus,
  run: (id: number) => ["agent-rows", "run", id] as const,
  runs: (collectionId: number) => ["agent-rows", "runs", collectionId] as const,
};

/** What the AI is told before the request, asked for once ``enabled``. */
export function useAgentInstructions(
  about: { scope: CollectionInput["agent_scope"]; size: number; askMissing: boolean },
  enabled: boolean,
) {
  return useQuery({
    queryKey: queryKeys.agentInstructions(about.scope, about.size, about.askMissing),
    queryFn: () => api.getAgentInstructions(about),
    enabled,
  });
}

/** What an agent row can use on this install. */
export function useAgentStatus(enabled = true) {
  return useQuery({ queryKey: agentKeys.status, queryFn: () => api.getAgentStatus(), enabled });
}

/** A list made from `input` as it stands, saved nowhere. */
export function agentTryBody(input: CollectionInput, collectionId: number | null, userId: number | null): AgentTryInput {
  return {
    ...(collectionId !== null && { collection_id: collectionId }),
    prompt: input.agent_prompt.trim(),
    scope: input.agent_scope,
    tools: input.agent_tools,
    max_steps: input.agent_max_steps,
    max_tokens: input.agent_max_tokens,
    max_searches: input.agent_max_searches,
    history: input.agent_history,
    ask_missing: input.agent_ask_missing,
    watched_pct: input.watched_pct,
    media: input.media,
    library_keys: input.library_keys,
    user_id: userId,
    size: input.size,
    max_runtime: input.max_runtime,
    min_year: input.min_year,
    max_year: input.max_year,
    min_rating: input.min_rating,
    recency: input.recency,
  };
}

/** What a try writes and what it costs. */
export function tryNote(status: AgentStatus, perPerson: boolean): string {
  return status.plan_ready && !perPerson
    ? "Nothing is written to Plex. It uses your AI plan."
    : "Nothing is written to Plex. It uses your AI provider, which may cost money.";
}

/** A list tried now, asked about again while it is being made. Leaving the page stops the asking.
 *  `startAt` is a try to go on with, and `onStarted` hears each new one's id. */
export function useAgentTry(startAt: number | null = null, onStarted?: (id: number) => void) {
  const [runId, setRunId] = useState<number | null>(startAt);
  const start = useMutation({ mutationFn: (body: AgentTryInput) => api.tryAgentRow(body) });
  const run = useQuery({
    queryKey: agentKeys.run(runId ?? 0),
    queryFn: () => api.getAgentRun(runId ?? 0),
    enabled: runId !== null,
    refetchInterval: (query) => (query.state.data?.status === "running" ? POLL_MS : false),
  });
  const running = start.isPending || (runId !== null && !run.isError && (!run.data || run.data.status === "running"));
  return {
    start,
    run,
    running,
    /** The run it ended as. */
    tried: runId !== null && !running ? run.data : undefined,
    runFailed: runId !== null && run.isError,
    go: (body: AgentTryInput) => {
      setRunId(null);
      start.mutate(body, {
        onSuccess: (started) => {
          setRunId(started.run_id);
          onStarted?.(started.run_id);
        },
      });
    },
    clear: () => {
      setRunId(null);
      start.reset();
    },
  };
}

/** A saved row's recent lists, newest first, asked again while one is being made. */
export function useAgentRuns(collectionId: number | null, userId?: number) {
  return useQuery({
    queryKey: [...agentKeys.runs(collectionId ?? 0), userId ?? null],
    queryFn: () => api.getAgentRuns(collectionId ?? 0, userId),
    enabled: collectionId !== null,
    refetchInterval: (query) =>
      query.state.data?.runs.some((run) => run.status === "running") ? POLL_MS : false,
  });
}

export function useMakeAgentList(collectionId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.makeAgentList(collectionId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: agentKeys.runs(collectionId) }),
  });
}

/** Ask for a change, or forget one. Saved at once, apart from the page's Save. */
export function useAgentChanges(collectionId: number) {
  const queryClient = useQueryClient();
  const store = ({ changes }: { changes: Collection["agent_changes"] }) =>
    queryClient.setQueryData<Collection[]>(queryKeys.collections, (rows) =>
      rows?.map((row) => (row.id === collectionId ? { ...row, agent_changes: changes } : row)),
    );
  const add = useMutation({ mutationFn: (text: string) => api.addAgentChange(collectionId, text), onSuccess: store });
  const remove = useMutation({
    mutationFn: (addedAt: string) => api.removeAgentChange(collectionId, addedAt),
    onSuccess: store,
  });
  return { add, remove };
}

/** How many titles a look-up found on the server, and how many of them this row's limits let in. */
function onServer({ found, held }: AgentStep): string {
  return held != null && held !== found ? `${held} on your server, ${found} can go in the row` : `${found} on your server`;
}

/** The look-ups, without the step that hands the list over. */
export function lookUps(steps: AgentStep[]): AgentStep[] {
  return steps.filter((step) => step.tool !== "build_row");
}

/** One look-up in words: what was asked, what came back, and what it did apart from what was asked. */
export function stepWords(step: AgentStep): { title: string; detail: string; did: string } {
  const { tool, asked, found, order } = step;
  switch (tool) {
    case "search_library":
      return {
        did: "Searched your library",
        title: asked ? `Your library: “${asked}”` : order ? `Your library, ${order}` : "Your library",
        detail: plural(found, "title"),
      };
    case "trending":
      return { did: "Looked at what’s trending", title: `Trending ${asked}`.trim(), detail: onServer(step) };
    case "web_search":
      return { did: "Searched the web", title: `Web search: “${asked}”`, detail: plural(found, "result") };
    case "check_titles":
      return { did: "Checked titles by name", title: `Checked ${asked}`.trim(), detail: onServer(step) };
    case "popular_here":
      return {
        did: "Looked at what people here watch",
        title: "What people here watch",
        detail: plural(found, "title"),
      };
    case "similar_titles":
      return {
        did: "Looked for similar titles",
        title: asked ? `Titles like “${asked}”` : "Similar titles",
        detail: plural(found, "title"),
      };
    case "their_watchlist":
      return { did: "Read their Watchlist", title: "Their Watchlist", detail: plural(found, "title") };
    case "person_taste":
      return { did: "Read what they watched", title: "What they watched", detail: plural(found, "title") };
    case "build_row":
      return { did: "Built the list", title: `Built the list “${asked}”`, detail: plural(found, "title") };
    default:
      return { did: "Looked something up", title: asked || tool, detail: plural(found, "result") };
  }
}

/** "24 seconds, 78,000 tokens" for a finished run. Google's program doesn't say how many tokens it used. */
export function runCost(run: Pick<AgentRun, "tokens" | "started_at" | "finished_at">): string {
  const ms = run.finished_at ? Date.parse(run.finished_at) - Date.parse(run.started_at) : NaN;
  return [
    Number.isFinite(ms) ? formatDuration(ms, "words") : "",
    run.tokens > 0 ? `${run.tokens.toLocaleString()} tokens` : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** The fields that change with who the list is for. */
export function agentScopePatch(scope: CollectionInput["agent_scope"], tools: AgentTool[]): Partial<CollectionInput> {
  return scope === "person"
    ? { agent_scope: scope, agent_tools: tools, build: "per_person" }
    : // The server refuses these on a row for everyone: nobody's Watchlist, and no per-person controls.
      {
        agent_scope: scope,
        agent_tools: tools.filter((tool) => tool !== "watchlist"),
        build: "shared",
        refresh_share: null,
        repeat_cooldown_days: null,
        avoid_rows: null,
      };
}

/** The confirm shown before a saved row changes who its list is for. */
export function describeScopeChange(saved: Collection, scope: CollectionInput["agent_scope"]): KindChange {
  const toEveryone = scope === "everyone";
  return {
    title: toEveryone ? "Make one list for everyone?" : "Make a list for each person?",
    lines: [
      "The row’s current list is dropped.",
      "A new one is made when it is next due, or when you press Make a new list now.",
    ],
    plexNote: !saved.enabled
      ? "This row is off, so nothing changes on Plex."
      : toEveryone
        ? "Saving removes each person’s row from Plex now. One shared row is built once it has a list."
        : "Saving removes the shared row from Plex now. Each person’s row is built once they have a list.",
    renameNote: null,
    rename: null,
    renameInSettings: null,
  };
}
