import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import { agentScopePatch, toolAvailable, type AgentTool } from "@/lib/rows/agent";
import { showDaysSummary } from "@/lib/rows/show-days";
import type { AgentStatus, CollectionInput, RowIdea } from "@/lib/types";

/** How often a search under way is asked about. */
const POLL_MS = 2000;
/** What an AI row made from an idea may look at: the libraries, what is like them, and what people here watch. */
const TOOLS: AgentTool[] = ["similar", "popular"];

/** The newest search for ideas and what the last good one found. Asked again while one is running. */
export function useRowIdeas(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.rowIdeas,
    queryFn: () => api.getRowIdeas(),
    enabled,
    refetchInterval: (query) => (query.state.data?.run?.status === "running" ? POLL_MS : false),
  });
}

export function useFindRowIdeas() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.findRowIdeas(),
    // Also when it was refused: another tab may have started one.
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.rowIdeas }),
  });
}

/** "Same for everyone · Films · Up to 100 minutes · Mon, Tue" */
export function ideaSummary(idea: RowIdea): string {
  const { min_year: first, max_year: last } = idea;
  return [
    idea.scope === "everyone" ? "Same for everyone" : "Picked for each person",
    { movie: "Films", show: "Shows", both: "Films and shows" }[idea.media],
    first && last ? `${first} to ${last}` : first ? `${first} or later` : last ? `Up to ${last}` : "",
    idea.max_runtime ? `Up to ${idea.max_runtime} minutes` : "",
    idea.show_days.length > 0 ? showDaysSummary(idea.show_days) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The new-row form an idea opens, and what it fills in. */
export function ideaRow(idea: RowIdea, status: AgentStatus): { to: string; state: Partial<CollectionInput> } {
  const held = {
    name: idea.name,
    media: idea.media,
    max_runtime: idea.max_runtime,
    min_year: idea.min_year,
    max_year: idea.max_year,
    show_days: idea.show_days,
  };
  if (idea.scope === "person") return { to: "/rows/new/full?template=picked-for-you", state: held };
  const tools = TOOLS.filter((tool) => toolAvailable(tool, status));
  return {
    to: "/rows/new/full?template=ai-agent",
    state: { ...held, ...agentScopePatch("everyone", tools), agent_prompt: idea.prompt },
  };
}
