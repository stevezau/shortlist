import { describe, expect, it } from "vitest";

import { withYear, yearBeside } from "@/lib/title-year";

describe("a title and its year", () => {
  it.each([
    ["Heat", 1995, "Heat (1995)", 1995],
    ["Lost in Space (2018)", 2018, "Lost in Space (2018)", null],
    ["Lost in Space (2018) ", 2018, "Lost in Space (2018) ", null],
    ["2012", 2009, "2012 (2009)", 2009],
    ["Blade Runner 2049", 2017, "Blade Runner 2049 (2017)", 2017],
    ["Heat", null, "Heat", null],
    ["Heat", undefined, "Heat", null],
  ])("shows the year once for %j, %j", (title, year, whole, beside) => {
    expect(withYear({ title, year })).toBe(whole);
    expect(yearBeside({ title, year })).toBe(beside);
  });
});
