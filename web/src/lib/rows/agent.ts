import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { formatDuration, plural } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import type { KindChange } from "@/lib/rows/row-kinds";
import type { AgentRun, AgentStep, AgentTryInput, Collection, CollectionInput } from "@/lib/types";

/** The API's limits on what a row is asked to do and what one list may cost. */
export const AGENT_PROMPT_MIN = 10;
export const AGENT_PROMPT_MAX = 2000;
export const AGENT_STEPS = { min: 4, max: 20 };
export const AGENT_TOKENS = { min: 20_000, max: 500_000 };
export const AGENT_CHANGE_MAX = 300;

/** How often a list being made is asked about. */
const POLL_MS = 2000;

export const AGENT_EXAMPLES = [
  "Films and shows people are talking about right now that we already have.",
  "Something light for a rainy Sunday, under two hours.",
  "Pick one director or actor in the news and build a row around their work.",
];

const agentKeys = {
  status: ["agent-rows", "status"] as const,
  run: (id: number) => ["agent-rows", "run", id] as const,
  runs: (collectionId: number) => ["agent-rows", "runs", collectionId] as const,
};

/** What an agent row can use on this install. */
export function useAgentStatus(enabled = true) {
  return useQuery({ queryKey: agentKeys.status, queryFn: () => api.getAgentStatus(), enabled });
}

export function useTryAgentRow() {
  return useMutation({ mutationFn: (body: AgentTryInput) => api.tryAgentRow(body) });
}

/** One run, asked again while it is running. Leaving the page stops the asking. */
export function useAgentRun(runId: number | null) {
  return useQuery({
    queryKey: agentKeys.run(runId ?? 0),
    queryFn: () => api.getAgentRun(runId ?? 0),
    enabled: runId !== null,
    refetchInterval: (query) => (query.state.data?.status === "running" ? POLL_MS : false),
  });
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

/** One look-up in words: what was asked, and what came back. */
export function stepWords(step: AgentStep): { title: string; detail: string } {
  const { tool, asked, found } = step;
  switch (tool) {
    case "search_library":
      return { title: asked ? `Your library: “${asked}”` : "Your library", detail: plural(found, "title") };
    case "trending":
      return { title: `Trending ${asked}`.trim(), detail: `${found} on your server` };
    case "web_search":
      return { title: `Web search: “${asked}”`, detail: plural(found, "result") };
    case "check_titles":
      return { title: `Checked ${asked}`.trim(), detail: `${found} on your server` };
    case "person_taste":
      return { title: "What they watched", detail: plural(found, "title") };
    case "build_row":
      return { title: `Built the list “${asked}”`, detail: plural(found, "title") };
    default:
      return { title: asked || tool, detail: plural(found, "result") };
  }
}

/** "24 seconds, 78,000 tokens" for a finished run. */
export function runCost(run: AgentRun): string {
  const tokens = `${run.tokens.toLocaleString()} tokens`;
  if (!run.finished_at) return tokens;
  const ms = Date.parse(run.finished_at) - Date.parse(run.started_at);
  return Number.isFinite(ms) ? `${formatDuration(ms, "words")}, ${tokens}` : tokens;
}

/** The fields that change with who the list is for. */
export function agentScopePatch(scope: CollectionInput["agent_scope"]): Partial<CollectionInput> {
  return scope === "person"
    ? { agent_scope: scope, build: "per_person" }
    : // The server refuses these three on a row for everyone.
      { agent_scope: scope, build: "shared", refresh_share: null, repeat_cooldown_days: null, avoid_rows: null };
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
