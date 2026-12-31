import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router";

import { api } from "@/lib/api";
import { mediaIn, searchedIn } from "@/lib/library-address";
import type { Media } from "@/lib/library-media";
import { agentScopePatch, type AgentTool, toolAvailable, useAgentRun } from "@/lib/rows/agent";
import type { AgentRun, AgentStatus, AgentTryInput } from "@/lib/types";

const TOOLS: AgentTool[] = ["trending", "web", "similar", "popular", "watchlist"];
/** Roomier than a new row's: a request here can be about anything. A row made from the answer keeps them. */
const LIMITS = { max_steps: 14, max_tokens: 250_000 };

const toolsFor = (status: AgentStatus) => TOOLS.filter((tool) => toolAvailable(tool, status));

/**
 * The longer AI search: it looks things up for a minute or two, then answers with a reason for each title. Its answer
 * is the `run` in the address, so a reload keeps it.
 */
export function useLibraryPick(params: URLSearchParams, onStarted: (runId: number) => void) {
  const made = useAgentRun(Number(params.get("run")) || null);
  const searched = searchedIn(params);
  const start = useMutation({ mutationFn: ({ body }: { searched: string; body: AgentTryInput }) => api.tryAgentRow(body) });
  // It starts in a moment, and by then the owner may be searching for something else.
  const now = useRef({ searched, onStarted });
  useEffect(() => {
    now.current = { searched, onStarted };
  });
  const about = start.variables?.searched === searched;
  const starting = start.isPending && about;
  const running = starting || made.running;
  return {
    /** Undefined until there is something to show of it. */
    run: starting ? undefined : made.run.data,
    running,
    answer: running ? undefined : made.tried,
    startError: start.isError && about ? start.error : null,
    readError: made.runFailed && !running ? made.run.error : null,
    readAgain: () => void made.run.refetch(),
    /** Start on the search in `at`, which can be newer than the address. */
    look: (at: URLSearchParams, prompt: string, userId: number | null, status: AgentStatus) => {
      const search = searchedIn(at);
      const scope = userId === null ? "everyone" : "person";
      const tools = agentScopePatch(scope, toolsFor(status)).agent_tools;
      start.mutate(
        {
          searched: search,
          body: { prompt, scope, tools, media: mediaIn(at), user_id: userId, watched_pct: 0, ...LIMITS },
        },
        {
          onSuccess: ({ run_id }) => {
            if (now.current.searched === search) now.current.onStarted(run_id);
          },
        },
      );
    },
  };
}

export type LibraryPick = ReturnType<typeof useLibraryPick>;

/** Opens the editor on an AI row that asks for this answer again. */
export function useRowFromAnswer() {
  const navigate = useNavigate();
  return (answer: AgentRun, prompt: string, media: Media, status: AgentStatus) => {
    // Who the answer was made for, not who the address names: a list for one person never becomes a row for everyone.
    const madeFor = answer.user_id;
    void navigate("/rows/new/full?template=ai-agent", {
      state: {
        ...agentScopePatch(madeFor === null ? "everyone" : "person", toolsFor(status)),
        agent_prompt: prompt,
        agent_max_steps: LIMITS.max_steps,
        agent_max_tokens: LIMITS.max_tokens,
        media,
        ...(madeFor === null ? {} : { audience: "subset", audience_user_ids: [madeFor], watched_pct: 0 }),
      },
    });
  };
}
