import { describe, expect, it } from "vitest";

import { draftChanges, labelFor } from "@/components/rows/editor/row-draft-diff";
import { toInput } from "@/lib/rows/collections";
import { FIELD_SETTING } from "@/lib/rows/row-kinds";
import type { CollectionInput } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";

describe("draftChanges — who sorts the row", () => {
  it("names the control and the two choices", () => {
    const saved = fullCollection({ pick_order: "rating" });

    const changes = draftChanges({ ...toInput(saved), sorted_by: "plex" }, saved);

    expect(changes).toEqual([{ label: "Who sorts this row", from: "Shortlist", to: "Plex" }]);
  });
});

describe("labelFor", () => {
  const editable = (Object.keys(FIELD_SETTING) as (keyof CollectionInput)[]).filter((key) => FIELD_SETTING[key]);

  it.each(editable)("names the control behind %s, never the field", (key) => {
    const label = labelFor(key);

    expect(label).not.toBe(key.replace(/_/g, " "));
    // "What kind of row is this?" is the dialog's question, not a name for a change.
    if (key !== "explore_brief") expect(label).not.toContain("?");
    expect(label.length).toBeGreaterThan(0);
  });

  it.each([
    ["poster", "Poster"],
    ["avoid_rows", "Keep out titles already in"],
    ["min_year", "Length, year and rating limits"],
    ["older_count", "History for AI web search"],
    ["build", "Row scope"],
    ["hub_anchor", "Position in the Recommended shelf"],
    ["sort_title_prefix", "Sort title prefix"],
  ] as const)("calls %s '%s'", (key, label) => {
    expect(labelFor(key)).toBe(label);
  });
});

describe("draftChanges: hiding a short row", () => {
  it("says off and the number", () => {
    const saved = fullCollection();

    const changes = draftChanges({ ...toInput(saved), min_titles: 5 }, saved);

    expect(changes).toEqual([{ label: "Hide the row when it has too few titles", from: "Off", to: "Fewer than 5 titles" }]);
  });
});

describe("draftChanges: where a trailer row's titles come from", () => {
  it("names the old and the new choice", () => {
    const saved = fullCollection({ trailer_row: true });

    const changes = draftChanges({ ...toInput(saved), titles_from: "ai" }, saved);

    expect(changes).toEqual([
      { label: "Where its titles come from", from: "Titles your rows found", to: "Titles AI finds" },
    ]);
  });
});

describe("draftChanges: the order of an AI row", () => {
  it("names the AI's order, which every other row calls something else", () => {
    const saved = fullCollection({ theme_mode: "agent", pick_order: "best" });

    const changes = draftChanges({ ...toInput(saved), pick_order: "rating" }, saved);

    expect(changes.map((change) => change.from)).toEqual(["The AI’s order"]);
  });
});
