import { describe, expect, it } from "vitest";

import { watchlistLine } from "@/lib/requests/watchlist-line";
import type { OnWatchlist } from "@/lib/types";

const NOW = new Date(2026, 0, 10, 12);
const on = (name: string, extra: Partial<OnWatchlist> = {}): OnWatchlist => ({
  name,
  since: new Date(2026, 0, 9, 23).toISOString(),
  offered: "",
  ...extra,
});

describe("watchlistLine", () => {
  it("says when one person added it", () => {
    expect(watchlistLine([on("Alex")], NOW)).toBe("on Alex’s Watchlist since yesterday");
  });

  it("gives the day, with no time of day, for an older one", () => {
    const since = new Date(2025, 11, 30, 8, 46).toISOString();
    const day = new Date(since).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
    expect(watchlistLine([on("Alex", { since })], NOW)).toBe(`on Alex’s Watchlist since ${day}`);
  });

  it("gives no date for a title that was there before Shortlist first looked", () => {
    expect(watchlistLine([on("Alex", { since: null })], NOW)).toBe("on Alex’s Watchlist");
  });

  it("says where one person was shown it", () => {
    expect(watchlistLine([on("Riley", { offered: "email" })], NOW)).toBe(
      "on Riley’s Watchlist, was in their last email",
    );
  });

  it("names a few people and counts many", () => {
    expect(watchlistLine([on("Sam"), on("Jo")], NOW)).toBe("on Sam’s and Jo’s Watchlists");
    expect(watchlistLine([on("A"), on("B"), on("C"), on("D")], NOW)).toBe("on 4 people’s Watchlists");
  });

  it("is empty when nobody has it", () => {
    expect(watchlistLine([], NOW)).toBe("");
  });
});
