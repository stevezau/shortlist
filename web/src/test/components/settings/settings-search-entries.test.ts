import { describe, expect, it } from "vitest";

import { resolveSettingsAnchor, searchSettings } from "@/components/settings/sections";

describe("settings search entries", () => {
  it("finds AI web search by the name of any of its search backends", () => {
    expect(searchSettings("keenable").map((e) => e.to)).toEqual([
      "/settings/connections#connection-web",
      "/settings/defaults#sources",
    ]);
  });

  it.each([
    ["schedule", "/rows"],
    ["language", "/settings/requests#request-language"],
    ["password", "/settings/requests#email"],
    ["delete", "/settings/system#danger"],
    ["quality", "/settings/requests#request-filing"],
    ["season", "/settings/requests#request-seasons"],
    ["tag", "/settings/requests#request-tag"],
    ["genre", "/settings/requests#request-genres"],
    ["rating", "/settings/requests#request-min-rating"],
    ["minimum", "/settings/requests#request-min-rating"],
  ])("finds the setting for %s", (word, to) => {
    expect(searchSettings(word).map((e) => e.to)).toContain(to);
  });

  it("sends Plex audit to the audit's own section", () => {
    expect(searchSettings("plex audit")[0]?.to).toBe("/settings/system#plex-audit");
    expect(resolveSettingsAnchor("plex-audit")).toEqual({ tab: "system", anchor: "plex-audit" });
  });
});
