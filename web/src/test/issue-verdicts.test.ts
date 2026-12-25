import { describe, expect, it } from "vitest";

import { verdictFor } from "@/lib/issue-verdicts";
import issuePage from "@/pages/issue.tsx?raw";

/** The `/support/sharing` fields the verdict reads. */
function sharing(over: Record<string, unknown> = {}) {
  return {
    error: null,
    rows_error: "",
    missing_excludes_for: [],
    accounts: [{ user: "kid", manage_sharing: true }],
    ...over,
  };
}

describe("the 'who can see which rows' verdict", () => {
  it("gives the all-clear when every account was read and hides what it should", () => {
    expect(verdictFor("sharing", sharing())).toEqual({
      bad: false,
      text: "Every row is hidden from everyone it does not belong to.",
    });
  });

  it("gives no all-clear when the rows could not be read from Plex", () => {
    const verdict = verdictFor("sharing", sharing({ rows_error: "Plex did not answer." }));

    expect(verdict).toEqual({
      bad: true,
      text: "Couldn't read your rows from Plex, so the share filters can't be checked against them. Plex did not answer.",
    });
  });

  it("gives no all-clear when plex.tv returned no accounts", () => {
    expect(verdictFor("sharing", sharing({ accounts: [] }))).toEqual({
      bad: true,
      text: "No Plex accounts came back from plex.tv, so nothing could be checked.",
    });
  });

  it("limits the all-clear to the accounts Shortlist manages when one is left alone", () => {
    const accounts = [
      { user: "kid", manage_sharing: true },
      { user: "jess", manage_sharing: false },
    ];

    expect(verdictFor("sharing", sharing({ accounts }))).toEqual({
      bad: false,
      text: "Every account Shortlist manages hides the rows that aren't theirs. The accounts left alone are listed below.",
    });
  });
});

describe("the verdict for a title the person was never given", () => {
  it("names a check the page offers", () => {
    const text = verdictFor("pick", { picks: [] })?.text ?? "";
    const named = /“(.+)”/.exec(text)?.[1];

    expect(named).toBeDefined();
    expect(issuePage).toContain(`label: "${named}"`);
  });
});
