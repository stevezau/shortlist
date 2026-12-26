import { describe, expect, it } from "vitest";

import { resolveSettingsAnchor, searchSettings } from "@/components/settings/sections";

describe("settings search entries", () => {
  it("finds AI web search by the name of any of its search backends", () => {
    expect(searchSettings("keenable").map((e) => e.to)).toEqual([
      "/settings/connections#connection-llm",
      "/settings/defaults#sources",
    ]);
  });

  it("sends Plex audit to the audit's own section", () => {
    expect(searchSettings("plex audit")[0]?.to).toBe("/settings/system#plex-audit");
    expect(resolveSettingsAnchor("plex-audit")).toEqual({ tab: "system", anchor: "plex-audit" });
  });
});
