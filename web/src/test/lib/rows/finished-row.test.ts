import { describe, expect, it } from "vitest";

import { blankInput } from "@/lib/rows/collections";
import { finishedRowSettings, isFinishedRow } from "@/lib/rows/row-kinds";
import { FINISHED_TEMPLATES } from "@/lib/rows/row-templates";
import { gapOptions } from "@/lib/rows/triggers";

describe("Because you just finished", () => {
  it("is a template that refreshes after a finished film or show", () => {
    const values = { ...blankInput(), ...FINISHED_TEMPLATES[0]?.values };

    expect(isFinishedRow(values)).toBe(true);
    expect(values.triggers?.map((trigger) => trigger.event)).toEqual(["finished_film", "finished_show"]);
    expect(values.trigger_gap_minutes).toBe(10);
  });

  it("offers no source list, watch counts or cadence", () => {
    const shown = finishedRowSettings();

    for (const hidden of ["candidate_sources", "max_seeds", "refresh_days"] as const) {
      expect(shown.has(hidden)).toBe(false);
    }
  });

  it("offers a shared row no gap under an hour", () => {
    expect(gapOptions(60, true).map((option) => option.minutes)).toEqual([60, 360, 1440]);
  });
});
