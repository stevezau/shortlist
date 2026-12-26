import { describe, expect, it } from "vitest";

import { daysOffered, emojiProblem, ruleProblem } from "@/lib/seasons/season-draft";
import type { DateRule } from "@/lib/types";

const fixed = (month: number, day: number): DateRule => ({
  kind: "fixed",
  month,
  day,
  nth: 1,
  weekday: 0,
  offset: 0,
});

describe("daysOffered", () => {
  it.each([
    [1, 31],
    [2, 29],
    [4, 30],
    [6, 30],
    [9, 30],
    [11, 30],
    [12, 31],
  ])("offers month %i up to day %i", (month, days) => {
    expect(daysOffered(month)).toBe(days);
  });
});

describe("ruleProblem", () => {
  it.each([
    [fixed(2, 29), "29 February isn't every year. Pick 28 February or 1 March."],
    [fixed(2, 30), "February has 28 days."],
    [fixed(4, 31), "April has 30 days."],
    [fixed(2, 28), null],
    [fixed(4, 30), null],
    [fixed(12, 31), null],
    [{ ...fixed(4, 31), kind: "nth" as const }, null],
  ])("judges %o", (rule, problem) => {
    expect(ruleProblem(rule)).toBe(problem);
  });
});

describe("emojiProblem", () => {
  it("allows eight characters and no more, counting an emoji as one", () => {
    expect(emojiProblem("🎃".repeat(8))).toBeNull();
    expect(emojiProblem("🎃".repeat(9))).toBe("Use one emoji, up to 8 characters.");
  });
});
