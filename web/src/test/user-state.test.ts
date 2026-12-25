import { describe, expect, it } from "vitest";

import { userState } from "@/lib/user-state";
import type { User } from "@/lib/types";

const user = (patch: Partial<User>) =>
  ({ enabled: true, restricted: false, restriction_profile: "", prefs: {}, ...patch }) as User;

describe("userState", () => {
  it.each([
    ["switched on", {}, "on"],
    ["switched off", { enabled: false }, "off"],
    ["paused", { prefs: { paused: true } }, "paused"],
    ["off and paused", { enabled: false, prefs: { paused: true } }, "off"],
    // The engine skips a restricted account with a profile.
    ["restricted with a profile", { restricted: true, restriction_profile: "older_kid" }, "off"],
    ["restricted with a profile and paused", { restricted: true, restriction_profile: "older_kid", prefs: { paused: true } }, "off"],
    ["restricted without a profile", { restricted: true }, "on"],
    // The engine still builds rows for a profile on an account plex.tv does not report restricted.
    ["a profile on an unrestricted account", { restriction_profile: "older_kid" }, "on"],
  ])("%s", (_name, patch, state) => {
    expect(userState(user(patch))).toBe(state);
  });
});
