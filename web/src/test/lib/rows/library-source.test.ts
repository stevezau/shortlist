import { describe, expect, it } from "vitest";

import { globalSources, sourceBlockedReason, SOURCES } from "@/lib/rows/sources";
import { pickExplanation, provenanceLabel } from "@/lib/runs/pick-provenance";
import { friendlyError } from "@/lib/runs/run-format";
import { sourceRole } from "@/lib/runs/trace";
import { withoutWebSearchWhenSeasonal } from "@/lib/seasons/seasonal-sources";
import type { Pick } from "@/lib/types";

const pick = (values: Partial<Pick>) => values as Pick;

describe("the library_similar source", () => {
  it("is listed after the two TMDB sources and is on by default", () => {
    expect(SOURCES[2]?.id).toBe("library_similar");
    expect(globalSources(undefined)).toEqual(["tmdb_similar", "tmdb_discover", "library_similar"]);
  });

  it("stays on for a seasonal row", () => {
    expect(withoutWebSearchWhenSeasonal(["library_similar"], ["halloween"])).toEqual(["library_similar"]);
  });

  it("needs titles to be compared", () => {
    const source = SOURCES.find((one) => one.id === "library_similar")!;
    expect(sourceBlockedReason(source, {})).toBeNull();
    expect(sourceBlockedReason(source, { "library.similarity": false })).toBe(
      "Turn on Compare titles by what they are about under Settings, Defaults to use this.",
    );
  });

  it("says which watched title a pick is like", () => {
    const one = pick({ sources: ["library_similar"], seed_title: "Aftersun" });
    expect(provenanceLabel(one)).toBe("In your library, like Aftersun");
    expect(pickExplanation(one)).toEqual({ reason: "Because you watched Aftersun", provenance: "" });
    expect(provenanceLabel(pick({ sources: ["library_similar", "trakt"] }))).toBe("suggested by Similar titles in your library + Related titles (Trakt)");
  });

  it("is named in a run's errors and trace", () => {
    expect(friendlyError("every candidate source failed: library_similar: boom")).toContain("from your library");
    expect(sourceRole("library_similar")).toBe("Titles in your libraries most like each recent watch above.");
  });
});
