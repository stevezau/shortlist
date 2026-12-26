import { describe, expect, it } from "vitest";

import snapshot from "../../../../openapi.snapshot.json";
import { ACTION_CHUNK, skippedLines } from "@/lib/requests/request-batches";

describe("ACTION_CHUNK", () => {
  it("equals the most ids the server takes in one inbox action", () => {
    const { RequestAction } = snapshot.components.schemas;
    expect(RequestAction.properties.ids.maxItems).toBe(ACTION_CHUNK);
  });
});

describe("skippedLines", () => {
  const outcome = (title: string, status: string, detail: string) => ({ title, status, detail });

  it.each([
    "skipped_claimed",
    "skipped_changed",
    "skipped_present",
    "skipped_refused",
    "skipped_not_sent",
    "skipped_not_found",
    "skipped_no_target",
    "skipped_no_seasons",
    "skipped_no_tvdb",
    "skipped_unsupported",
  ])("says why a title was left out as %s", (status) => {
    expect(skippedLines([outcome("Teacup", status, "The reason.")])).toEqual(["Skipped Teacup: The reason."]);
  });

  it("says nothing about a title that was sent, or one whose send may have gone through", () => {
    const outcomes = [outcome("Sent", "requested", ""), outcome("Unsure", "error", "Check the app.")];

    expect(skippedLines(outcomes)).toEqual([]);
  });

  it("gives a reason many titles share once, with how many", () => {
    const shared = ["A", "B", "C", "D"].map((title) => outcome(title, "skipped_not_sent", "No quality profile."));

    expect(skippedLines([...shared, outcome("Teacup", "skipped_present", "Already there.")])).toEqual([
      "Skipped 4 titles: No quality profile.",
      "Skipped Teacup: Already there.",
    ]);
  });
});
