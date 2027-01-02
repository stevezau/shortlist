import { describe, expect, it } from "vitest";

import { overseerrLine, restLine, rowsThatSend, sentWithoutAsking, strongestLine } from "@/lib/requests/without-asking";

const RULES = { minDemand: 2, minRating: 7.3, autoMinDemand: 4, autoMinRating: 7.5, maxPerRun: 5, languageMode: "any" as const };

describe("strongestLine", () => {
  it.each([
    [{}, "Only the strongest: wanted by 4 people or more and rated 7.5 or higher on IMDb. Up to 5 a run."],
    [{ autoMinDemand: 1, minDemand: 1 }, "Only the strongest: rated 7.5 or higher on IMDb. Up to 5 a run."],
    // A number below the rule never applies, so the rule's own number is the one that holds.
    [{ autoMinRating: 6 }, "Only the strongest: wanted by 4 people or more and rated 7.3 or higher on IMDb. Up to 5 a run."],
    [{ autoMinDemand: 2, autoMinRating: 7.3 }, "Every title that passes your rules. Up to 5 a run."],
    [{ autoMinDemand: 1, autoMinRating: 0 }, "Every title that passes your rules. Up to 5 a run."],
    [
      { autoMinDemand: 1, autoMinRating: 0, languageMode: "prefer" as const },
      "Every title that passes your rules. Other languages need a higher rating. Up to 5 a run.",
    ],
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
    ["none", /asks for your OK as well/],
    [null, /^$/],
  ] as const)("says what Overseerr does with a request: %s", (approval, line) => {
    expect(overseerrLine(approval)).toMatch(line);
  });
});

describe("sentWithoutAsking", () => {
  it.each([
    [false, "off", 0, "Nothing is sent until you press Send."],
    [false, "wait", 0, "Nothing is sent until you press Send."],
    [true, "off", 0, "Sent without asking you: the strongest titles your rows find."],
    [true, "wait", 0, "Sent without asking you: the strongest titles your rows find."],
    [false, "send_suggested", 0, "Sent without asking you: suggested titles people ask for."],
    [false, "send_all", 0, "Sent without asking you: anything people ask for."],
    [false, "wait", null, ""],
    [false, "send_all", null, "Sent without asking you: anything people ask for."],
    [false, "wait", 1, "Sent without asking you: titles from 1 row with its own setting."],
    [false, "send_all", 2, "Sent without asking you: titles from 2 rows with their own setting and anything people ask for."],
    [
      true,
      "send_all",
      0,
      "Sent without asking you: the strongest titles your rows find and anything people ask for.",
    ],
  ] as const)("auto-send %s, Watchlist requests %s and %s rows that send", (autoSend, mode, rows, line) => {
    expect(sentWithoutAsking(autoSend, mode, rows)).toBe(line);
  });
});

describe("rowsThatSend", () => {
  const rows = [
    { enabled: true, build: "per_person", req_auto_send: true },
    { enabled: false, build: "per_person", req_auto_send: true },
    { enabled: true, build: "shared", req_auto_send: true },
    { enabled: true, build: "per_person", req_auto_send: false },
    { enabled: true, build: "per_person", req_auto_send: null },
  ] as const;

  it("counts rows for each person that are on and send by their own setting, and none while the server sends", () => {
    expect(rowsThatSend(rows, false)).toBe(1);
    expect(rowsThatSend(rows, true)).toBe(0);
  });

  it("is unknown until the rows are read, unless the server sends", () => {
    expect(rowsThatSend(undefined, false)).toBeNull();
    expect(rowsThatSend(undefined, true)).toBe(0);
  });
});
