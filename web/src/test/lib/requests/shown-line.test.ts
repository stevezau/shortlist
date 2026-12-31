import { describe, expect, it } from "vitest";

import { shownLine } from "@/lib/requests/shown-line";

describe("shownLine", () => {
  it.each([
    [[], [], ""],
    [["Sarah"], [], "in Sarah’s row"],
    [["Mike", "Sarah"], [], "in Mike’s and Sarah’s rows"],
    [["A", "B", "C", "D"], [], "in 4 people’s rows"],
    [[], ["Mike", "Sarah"], "emailed to Mike and Sarah"],
    [["Sarah"], ["A", "B", "C", "D"], "in Sarah’s row, emailed to 4 people"],
  ])("names up to three people and counts more: %j, %j", (inRows, emailed, line) => {
    expect(shownLine(inRows, emailed)).toBe(line);
  });
});
