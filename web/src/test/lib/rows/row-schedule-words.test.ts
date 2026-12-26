import { describe, expect, it } from "vitest";

import { nextRunWords, titlesChangeWords } from "@/lib/rows/row-schedule-words";

describe("nextRunWords", () => {
  it("says a row with no schedule runs only when asked", () => {
    expect(nextRunWords("  ", null)).toBe("It only runs when you press Run now.");
  });

  it("puts a schedule that isn't saved yet in words", () => {
    expect(nextRunWords("30 3 * * *", null)).toBe("It runs every day at 3:30 AM (server time).");
  });

  it("ignores a next run that isn't a date", () => {
    expect(nextRunWords("30 3 * * *", "soon")).toBe("It runs every day at 3:30 AM (server time).");
  });

  it("says a schedule it can't put in words still runs on its own", () => {
    expect(nextRunWords("0 3 1 * *", null)).toBe("It runs on its own schedule.");
  });
});

describe("titlesChangeWords", () => {
  const row = { followsAWatch: false, hasCadence: true, cadence: 8, inheriting: false };

  it.each([
    ["a row that follows a watch", { followsAWatch: true }, "Its titles change every night, because it follows their latest watch."],
    ["a row with no cadence of its own, such as a shared one", { hasCadence: false }, "Its titles are picked again every time it runs."],
    ["a cadence not loaded yet", { cadence: null }, "Its titles change as often as the global default says."],
    ["a frozen row", { cadence: 0 }, "Its titles never change once it is built."],
    ["a nightly row", { cadence: 1 }, "Its titles change every night."],
    ["a cadence set on the row", {}, "Its titles change on a cycle of 8 days."],
    ["an inherited cadence", { inheriting: true }, "Its titles change on a cycle of 8 days (the global default)."],
  ])("describes %s", (_what, patch, words) => {
    expect(titlesChangeWords({ ...row, ...patch })).toBe(words);
  });
});
