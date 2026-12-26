import { describe, expect, it } from "vitest";

import { rowOverrides } from "@/lib/rows/collections";
import { fullCollection as row } from "@/test/support/collection-builders";

describe("rowOverrides on an AI row", () => {
  const own = { mode: "own", text: "Only films before 2000." } as const;

  it("never badges web-search instructions: an AI row is filled from its theme and searches nothing", () => {
    const parts = rowOverrides(row({ theme_id: 3, candidate_sources: ["llm_web"], ai_instructions: own }), null, {});

    expect(parts.some((part) => part.startsWith("AI instructions"))).toBe(false);
  });

  it("badges the row's own prompt guidance in its own words", () => {
    expect(rowOverrides(row({ theme_id: 3, ai_instructions: own }), null)).toContain("AI prompt: own");
    expect(
      rowOverrides(row({ theme_id: 3, ai_instructions: { mode: "add", text: "No horror." } }), null),
    ).toContain("AI prompt: adds to the default");
    expect(rowOverrides(row({ theme_id: 3 }), null).some((part) => part.startsWith("AI prompt"))).toBe(false);
  });

  it("says when the row's AI is paused", () => {
    expect(rowOverrides(row({ theme_id: 3, ai_paused: true }), null)).toContain("AI paused");
    expect(rowOverrides(row({ theme_id: 3, ai_paused: false }), null)).not.toContain("AI paused");
  });

  it("leaves an ordinary row's badges as they were", () => {
    const parts = rowOverrides(row({ candidate_sources: ["llm_web"], ai_instructions: own }), null, {});

    expect(parts).toContain("AI instructions: own");
    expect(parts).not.toContain("AI prompt: own");
  });

  it.each([{ refresh_share: 0.5 }, { repeat_cooldown_days: 30 }, { avoid_rows: ["picked"] }])(
    "says an AI row has its own refresh rules when it sets %o",
    (patch) => {
      expect(rowOverrides(row({ theme_id: 3, ...patch }), null)).toContain("Own refresh rules");
      expect(rowOverrides(row(patch), null)).not.toContain("Own refresh rules");
    },
  );

  it("shows no refresh badge on an AI row at the defaults", () => {
    expect(rowOverrides(row({ theme_id: 3 }), null)).not.toContain("Own refresh rules");
  });
});
