import { describe, expect, it } from "vitest";

import { stepWords, aiAccess, isOwnWords } from "@/lib/rows/agent";
import { findRowTemplate } from "@/lib/rows/row-templates";

describe("a look-up in words", () => {
  it("tells titles held apart from titles the row can use", () => {
    expect(stepWords({ tool: "check_titles", asked: "3 titles", found: 0, held: 3, order: null }).detail).toBe(
      "3 on your server, 0 can go in the row",
    );
    expect(stepWords({ tool: "check_titles", asked: "3 titles", found: 3, held: 3, order: null }).detail).toBe(
      "3 on your server",
    );
  });

  it("counts trending titles outside the row's limits as held", () => {
    expect(stepWords({ tool: "trending", asked: "films this day", found: 0, held: 11, order: null })).toEqual({
      did: "Looked at what’s trending",
      title: "Trending films this day",
      detail: "11 on your server, 0 can go in the row",
    });
  });

  it("words a search given only a sort as the order it is", () => {
    expect(stepWords({ tool: "search_library", asked: "", found: 2, held: null, order: "highest rated" }).title).toBe(
      "Your library, highest rated",
    );
  });
});

describe("aiAccess", () => {
  it.each([
    [false, false, "none"],
    [false, true, "plan"],
    [true, false, "key"],
    [true, true, "key"],
  ] as const)("reads ai_ready %s and plan_ready %s as %s", (ai_ready, plan_ready, access) => {
    expect(aiAccess({ ai_ready, plan_ready })).toBe(access);
  });
});

describe("whether a request is the owner's own words", () => {
  it.each([
    ["the request a new row starts with", findRowTemplate("ai-agent")!.values.agent_prompt!, false],
    ["whitespace only", "  \n ", false],
    ["an example's words", " Heist films ", false],
    ["words of their own", "Films about trains", true],
  ])("%s", (_name, request, own) => {
    expect(isOwnWords(request)).toBe(own);
  });
});
