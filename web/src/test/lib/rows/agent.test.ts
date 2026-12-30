import { describe, expect, it } from "vitest";

import { stepWords } from "@/lib/rows/agent";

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
