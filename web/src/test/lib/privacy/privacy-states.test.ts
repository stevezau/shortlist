import { describe, expect, it } from "vitest";

import { accountSummary, hidesEveryRow } from "@/lib/privacy/privacy-grid";
import { knownState } from "@/lib/privacy/privacy-states";
import type { AccountPrivacy, PrivacyStatus } from "@/lib/types";

const account = {
  state: "from_a_newer_server",
  user_id: 1,
  slug: "kid",
  hides: ["shortlist_sam"],
  missing: [],
} as unknown as AccountPrivacy;
const status = { rows_on_plex: ["shortlist_sam"], error: "", rows_error: "" } as unknown as PrivacyStatus;

describe("an account state this build doesn't know", () => {
  it("is not checked, and never counts as hiding a row", () => {
    expect(knownState(account.state)).toBe("unknown");
    expect(accountSummary(account, status)).toMatchObject({ hidden: 0, unknown: 1 });
    expect(hidesEveryRow(account, status)).toBe(false);
  });
});
