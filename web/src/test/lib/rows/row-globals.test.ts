import { describe, expect, it } from "vitest";

import { idleHoldGlobal, refreshDaysGlobal } from "@/lib/rows/row-globals";

describe("inherited day counts", () => {
  it("says day, not days, for one", () => {
    expect(idleHoldGlobal({ "recommendations.idle_hold_days": 1 })).toBe("held up to 1 day");
    expect(refreshDaysGlobal({ "recommendations.refresh_days": 1 })).toBe("every night");
    expect(refreshDaysGlobal({ "recommendations.refresh_days": 8 })).toBe("every 8 days");
  });
});
