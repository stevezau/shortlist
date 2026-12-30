import { describe, expect, it } from "vitest";

import { holdsSummary, type HoldDraft } from "@/lib/requests/request-holds";

const draft = (genres: number[] = [], tags: string[] = []): HoldDraft => ({
  genres,
  tags: tags.map((name, index) => ({ id: index + 1, name })),
  companies: [],
  minRating: null,
});

describe("holdsSummary", () => {
  it.each([
    [draft(), draft(), "No genres or tags picked"],
    [draft([27], ["anime"]), draft(), "Movies: Horror, anime. Shows: none."],
    [draft(), draft([], ["a", "b", "c", "d"]), "Movies: none. Shows: 4 picked."],
    [{ ...draft([27]), minRating: 8 }, draft(), "Movies: Horror (1 exception). Shows: none."],
    [{ ...draft(), minRating: 8 }, draft(), "No genres or tags picked"],
  ])("names what is picked", (movies, shows, line) => {
    expect(holdsSummary(movies, shows)).toBe(line);
  });
});
