import { describe, expect, it } from "vitest";

import { draftChanges } from "@/components/rows/row-draft-diff";
import { toInput } from "@/lib/collections";
import { fullCollection } from "@/test/collection-builders";

describe("draftChanges — who sorts the row", () => {
  it("names the control and the two choices", () => {
    const saved = fullCollection({ pick_order: "rating" });

    const changes = draftChanges({ ...toInput(saved), sorted_by: "plex" }, saved);

    expect(changes).toEqual([{ label: "Who sorts this row", from: "Shortlist", to: "Plex" }]);
  });
});
