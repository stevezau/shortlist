import { describe, expect, it } from "vitest";

import { overseerrLine, restLine, strongestLine } from "@/lib/requests/without-asking";

const RULES = { minDemand: 2, minRating: 7.3, autoMinDemand: 4, autoMinRating: 7.5, maxPerRun: 5 };

describe("strongestLine", () => {
  it.each([
    [{}, "Only the strongest: wanted by 4 people or more and rated 7.5 or higher on IMDb. Up to 5 a run."],
    [{ autoMinDemand: 1, minDemand: 1 }, "Only the strongest: rated 7.5 or higher on IMDb. Up to 5 a run."],
    // A number below the rule never applies, so the rule's own number is the one that holds.
    [{ autoMinRating: 6 }, "Only the strongest: wanted by 4 people or more and rated 7.3 or higher on IMDb. Up to 5 a run."],
    [{ autoMinDemand: 2, autoMinRating: 7.3 }, "Every title that passes your rules. Up to 5 a run."],
    [{ autoMinDemand: 1, autoMinRating: 0 }, "Every title that passes your rules. Up to 5 a run."],
  ])("names what goes without asking: %j", (changed, line) => {
    expect(strongestLine({ ...RULES, ...changed }, "IMDb")).toBe(line);
  });
});

describe("restLine", () => {
  it("says who decides on everything else", () => {
    expect(restLine(true)).toBe("Everything else waits for you on the Requests page.");
    expect(restLine(false)).toBe("Nothing downloads until you press Send on the Requests page.");
  });
});

describe("overseerrLine", () => {
  it.each([
    ["all", /on its own\.$/],
    ["partial", /some requests on its own/],
    ["none", /twice/],
    [null, /^$/],
  ] as const)("says what Overseerr does with a request: %s", (approval, line) => {
    expect(overseerrLine(approval)).toMatch(line);
  });
});
