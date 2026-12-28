import { describe, expect, it } from "vitest";

import { matchStrength, provenanceLabel } from "@/lib/runs/pick-provenance";
import type { Pick } from "@/lib/types";

function pick(over: Partial<Pick> = {}): Pick {
  return {
    rank: 1,
    title: "The Sandman",
    reason: "Because you watched The Pitt",
    ...over,
  } as Pick;
}

describe("provenanceLabel", () => {
  it("says a requested title is there because they asked for it, with no match strength", () => {
    // "suggested by requests" is the source id showing through; nothing suggested it, and there is
    // no ranking to grade — they asked for it.
    expect(provenanceLabel(pick({ sources: ["requests"], affinity: 1.0 }))).toBe("they asked for it");
    expect(provenanceLabel(pick({ sources: ["requests"], affinity: null }))).toBe("they asked for it");
  });

  it("says a watchlist title is there because it is on their watchlist", () => {
    expect(provenanceLabel(pick({ sources: ["watchlist"], affinity: 1.0 }))).toBe("it's on their watchlist");
  });

  it("names the source and how strong the match was", () => {
    expect(
      provenanceLabel(pick({ sources: ["tmdb_similar"], affinity: 1.0 })),
    ).toBe("suggested by Similar titles (TMDB), close match");
  });

  it("names the seasonal list without claiming a match strength it never measured", () => {
    expect(provenanceLabel(pick({ sources: ["season"], affinity: 0.75 }))).toBe(
      "suggested by Seasonal list",
    );
  });

  it("admits when a pick was only loosely related", () => {
    // The reported bug: The Sandman sat near the bottom of TMDB's list for a medical drama and was
    // presented exactly like a top match. Now it says so.
    expect(
      provenanceLabel(pick({ sources: ["tmdb_similar"], affinity: 0.4 })),
    ).toBe("suggested by Similar titles (TMDB), loosely related");
  });

  it("claims no strength for a source that does not rank its suggestions", () => {
    // Trakt and the AI sources report the neutral 1.0 because they have no list position to give —
    // rendering that as "close match" would be inventing a measurement.
    expect(provenanceLabel(pick({ sources: ["llm_web"], affinity: 1.0 }))).toBe(
      "suggested by AI web search",
    );
    expect(provenanceLabel(pick({ sources: ["trakt"], affinity: 1.0 }))).toBe(
      "suggested by Related titles (Trakt)",
    );
  });

  it("claims no strength for tmdb_discover, which never measured one", () => {
    // "popular in genres you like" is permanently 1.0 — matching on the `tmdb_` prefix stamped
    // "close match" on every discover pick forever.
    expect(
      provenanceLabel(pick({ sources: ["tmdb_discover"], affinity: 1.0 })),
    ).toBe("suggested by Popular in their favourite genres (TMDB)");
    expect(
      provenanceLabel(pick({ sources: ["cold_start"], affinity: 1.0 })),
    ).toBe("suggested by Popular on this server");
  });

  it("reads sensibly when both TMDB sources found it", () => {
    expect(
      provenanceLabel(
        pick({ sources: ["tmdb_discover", "tmdb_similar"], affinity: 0.9 }),
      ),
    ).toBe("suggested by Similar titles and favourite genres (TMDB), close match");
  });

  it("lists every source when more than one found it", () => {
    expect(provenanceLabel(pick({ sources: ["llm_library", "trakt"] }))).toBe(
      "suggested by AI, from your library + Related titles (Trakt)",
    );
  });

  it("says nothing for picks made before provenance was recorded", () => {
    expect(provenanceLabel(pick())).toBe("");
    expect(provenanceLabel(pick({ sources: [] }))).toBe("");
  });
});

describe("matchStrength", () => {
  it("splits the range at the boundaries the copy promises", () => {
    expect(matchStrength(1.0)).toBe("close");
    expect(matchStrength(0.8)).toBe("close");
    expect(matchStrength(0.79)).toBe("related");
    expect(matchStrength(0.5)).toBe("related");
    expect(matchStrength(0.49)).toBe("loose");
  });
});
