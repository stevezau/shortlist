import { describe, expect, it } from "vitest";

import { ApiError, ERROR_CODE } from "@/lib/api";
import { needsSetup } from "@/lib/seasons/season-draft";

describe("needsSetup", () => {
  it.each([ERROR_CODE.tmdbKeyMissing, ERROR_CODE.plexNotConnected])(
    "treats a refusal coded %j as a missing setup step, whatever its words",
    (code) => {
      expect(needsSetup(new ApiError(503, "Reworded.", { code }))).toBe(true);
    },
  );

  it("leaves any other failure to Retry", () => {
    expect(needsSetup(new ApiError(503, "Plex didn't answer."))).toBe(false);
    expect(needsSetup(new ApiError(503, "Add a TMDB API key in Settings first."))).toBe(false);
  });
});
