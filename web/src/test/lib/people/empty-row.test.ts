import { describe, expect, it } from "vitest";

import { emptyRowSentence, emptyRowText, notBuiltText } from "@/lib/people/empty-row";

describe("a row hidden for too few titles", () => {
  it("says so on the row, beside the row's name and in a run's list", () => {
    expect(emptyRowText("too_few", "Sarah")).toBe("Nothing yet: not enough titles fit Sarah, so this row isn’t shown.");
    expect(emptyRowSentence("Heists", "too_few", "Sarah")).toBe(
      "Nothing in “Heists”: not enough titles fit Sarah, so it isn’t shown.",
    );
    expect(notBuiltText("too_few")).toBe("Not built: too few titles");
  });
});
