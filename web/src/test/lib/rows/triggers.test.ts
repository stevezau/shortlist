import { describe, expect, it } from "vitest";

import { triggerGenres } from "@/lib/rows/triggers";

describe("the genres a refresh can be limited to", () => {
  it("offers only the names the row's kind of title can carry", () => {
    expect(triggerGenres("movie")).toContain("Science Fiction");
    expect(triggerGenres("movie")).not.toContain("Sci-Fi & Fantasy");
    expect(triggerGenres("show")).toContain("War & Politics");
    expect(triggerGenres("show")).not.toContain("War");
    expect(triggerGenres("both")).toEqual(expect.arrayContaining(["Science Fiction", "Sci-Fi & Fantasy", "War"]));
  });

  it("keeps one already picked, so it can be unticked", () => {
    expect(triggerGenres("movie", ["Reality"])).toContain("Reality");
  });
});
