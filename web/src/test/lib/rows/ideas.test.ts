import { describe, expect, it } from "vitest";

import { ideaRow, ideaSummary } from "@/lib/rows/ideas";
import type { AgentStatus } from "@/lib/types";
import { rowIdea } from "@/test/support/idea-fixtures";

const STATUS = {
  ai_ready: false,
  plan_ready: true,
  web_search_available: true,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: true,
} as AgentStatus;

describe("ideaSummary", () => {
  it.each([
    [{}, "Same for everyone · Films"],
    [{ scope: "person", media: "both" }, "Picked for each person · Films and shows"],
    [{ media: "show", min_year: 2000, max_year: 2009 }, "Same for everyone · Shows · 2000 to 2009"],
    [{ min_year: 2010 }, "Same for everyone · Films · 2010 or later"],
    [{ max_year: 1979 }, "Same for everyone · Films · Up to 1979"],
    [{ max_runtime: 100 }, "Same for everyone · Films · Up to 100 minutes"],
  ] as const)("says what %o is", (over, words) => {
    expect(ideaSummary(rowIdea(over as Parameters<typeof rowIdea>[0]))).toBe(words);
  });

  it("names the days it shows on", () => {
    expect(ideaSummary(rowIdea({ show_days: [1, 2] }))).toMatch(/^Same for everyone · Films · .*Mon.*Tue/);
  });
});

describe("ideaRow", () => {
  it("opens a picked row with the idea's limits and no AI in it", () => {
    const { to, state } = ideaRow(
      rowIdea({ scope: "person", name: "Short Enough", max_runtime: 100, show_days: [1, 2, 3, 4], prompt: "" }),
      STATUS,
    );
    expect(to).toBe("/rows/new/full?template=picked-for-you");
    expect(state).toEqual({
      name: "Short Enough",
      media: "movie",
      max_runtime: 100,
      min_year: null,
      max_year: null,
      show_days: [1, 2, 3, 4],
    });
  });

  it("opens an AI row for everyone with its description, and no look at the web or requests", () => {
    const { to, state } = ideaRow(rowIdea({ min_year: 1980, max_year: 1999 }), STATUS);
    expect(to).toBe("/rows/new/full?template=ai-agent");
    expect(state).toMatchObject({
      name: "Crooks and Capers",
      agent_scope: "everyone",
      agent_prompt: "Heist films with a sense of humour.",
      agent_tools: ["similar", "popular"],
      min_year: 1980,
      max_year: 1999,
    });
  });

  it("leaves out what people here watch where nothing is watched by two people", () => {
    const { state } = ideaRow(rowIdea(), { ...STATUS, popular_available: false });
    expect(state.agent_tools).toEqual(["similar"]);
  });
});
