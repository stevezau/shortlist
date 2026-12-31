import { describe, expect, it } from "vitest";

import { verdictFor } from "@/lib/issue-verdicts";
import issuePage from "@/pages/issue.tsx?raw";

/** The `/support/sharing` fields the verdict reads. */
function sharing(over: Record<string, unknown> = {}) {
  return {
    error: null,
    rows_error: "",
    rows_on_plex: ["shortlist_kid"],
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
      text: "Every account Shortlist manages hides every other person's row. Set to be left alone: jess. The text below says what that means for them.",
    });
  });

  it("says there is nothing to hide when no per-person row is on Plex", () => {
    expect(verdictFor("sharing", sharing({ rows_on_plex: [] }))).toEqual({
      bad: false,
      text: "No per-person rows exist on Plex yet, so there is nothing to hide.",
    });
  });
});

describe("the Plex drift verdict", () => {
  const drift = (over: Record<string, unknown>) =>
    verdictFor("drift", { error: null, plex_count: 0, marked_count: 0, missing_on_plex: [], orphans_on_plex: [], ...over });

  it("says labels are lost, not that rows are missing, when more collections are ours than are labelled", () => {
    expect(drift({ marked_count: 3, plex_count: 1, missing_on_plex: [{}, {}] })).toEqual({
      bad: true,
      text: "2 collections of ours have lost their label, so Plex cannot hide them. The rows are still on Plex.",
    });
  });

  it("counts one of each in the singular", () => {
    expect(drift({ missing_on_plex: [{}], orphans_on_plex: [{}] })?.text).toBe(
      "1 row missing from Plex, 1 unexpected collection on it.",
    );
  });
});

describe("the connection verdict", () => {
  const person = (over: Record<string, unknown>) => ({
    user: "kid",
    has_token: true,
    libraries_read: ["1"],
    never_read: [],
    ...over,
  });

  it("reports a failed read instead of blaming every person", () => {
    const users = [person({ has_token: false }), person({ user: "jess", has_token: false })];

    expect(verdictFor("connection", { error: "Timed out.", users, problems: ["kid", "jess"] })).toEqual({
      bad: true,
      text: "Couldn't check everyone's access. Timed out.",
    });
  });

  it("names the people with no share token", () => {
    const users = [person({ has_token: false }), person({ user: "jess" })];

    expect(verdictFor("connection", { error: null, users, problems: ["kid"] })).toEqual({
      bad: true,
      text: "Not fully readable: kid.",
    });
  });

  it("faults a person none of whose libraries has ever been read", () => {
    const users = [person({ libraries_read: [], never_read: ["1", "2"] })];

    expect(verdictFor("connection", { error: null, users, problems: [], unread: ["kid"] })).toEqual({
      bad: true,
      text: "Not fully readable: kid.",
    });
  });

  it("does not fault a person who only has a library never read", () => {
    const users = [person({ never_read: ["2"] })];

    expect(verdictFor("connection", { error: null, users, problems: [], unread: ["kid"] })).toEqual({
      bad: false,
      text: "A library has never been read for: kid. That is expected if it isn't shared with them. If it is, reads are failing.",
    });
  });
});

describe("the one-person verdict", () => {
  const libraries = [{ ever_read: true }, { ever_read: false }];

  it("does not fault a library that may simply not be shared", () => {
    expect(verdictFor("person", { libraries, never_read: ["2"] })).toEqual({
      bad: false,
      text: "Shortlist has never read one library for this person. That is expected if it isn't shared with them. If it is, reads are failing.",
    });
  });

  it("faults a person none of whose libraries has ever been read", () => {
    expect(verdictFor("person", { libraries: [{ ever_read: false }], never_read: ["1"] })).toEqual({
      bad: true,
      text: "Shortlist has never been able to read any library for this person, so their watches are not counted.",
    });
  });
});

describe("a failed library listing in the one-person check", () => {
  it("is reported before anything else", () => {
    expect(verdictFor("person", { libraries: [], never_read: [], error: "Plex isn't connected." })).toEqual({
      bad: true,
      text: "Couldn't read your libraries from Plex, so some may be missing here. Plex isn't connected.",
    });
  });
});

describe("the verdict for a title that has left its row", () => {
  it("says until when it was there, not that it was never given", () => {
    const past = [{ title: "Teacup", row: "picked", until: "run #7" }];

    expect(verdictFor("pick", { picks: [], past })).toEqual({
      bad: false,
      text: "Teacup was in picked until run #7. It isn't in their rows now.",
    });
  });
});

describe("the funnel verdict", () => {
  it("says the counts are a sample when a source returned more than was recorded", () => {
    const stages = [{ pooled: 40, partial: true }];

    expect(verdictFor("funnel", { run_id: 1, delivered: 12, stages })?.text).toBe(
      "40 candidates recorded, 12 delivered. Only a sample is recorded, so sources returned more.",
    );
  });
});

describe("the funnel verdict when a row got nothing", () => {
  it("names the row and why", () => {
    const data = {
      run_id: 1,
      person: "mike",
      delivered: 25,
      stages: [{ pooled: 21 }],
      empty_rows: [{ name: "Because you watched {top_seed}", reason: "no_movies" }],
    };

    expect(verdictFor("funnel", data)).toEqual({
      bad: true,
      text: "21 candidates recorded, 25 delivered. Nothing in “Because you watched …”: mike hasn’t watched any films, and this row is built from them.",
    });
  });
});

describe("the funnel verdict for a row named after the person", () => {
  it("fills {user} with the name their rows show", () => {
    const data = {
      run_id: 1,
      person: "Quinn H",
      row_user: "Quinny",
      delivered: 25,
      stages: [{ pooled: 21 }],
      empty_rows: [{ name: "{user}'s picks", reason: "no_movies" }],
    };

    expect(verdictFor("funnel", data)?.text).toContain("Nothing in “Quinny's picks”: Quinn H hasn’t watched");
  });
});

describe("the read-as verdict", () => {
  it("is a fault when Plex gave no answer at all", () => {
    expect(verdictFor("read-as", { status_code: 0 })).toEqual({
      bad: true,
      text: "Plex gave no answer to this person's own token. The reason is below.",
    });
  });
});

describe("counts of one in verdicts", () => {
  it.each([
    ["rows", { rows: [{ enabled: true }] }, '1 of 1 row is on. Each setting shows the value in use. "global" is inherited, "row" is an override.'],
    ["jobs", { failed: 1 }, "1 background job failed."],
    ["timeline", { entries: [{}] }, "1 thing happened, newest first, in your local time."],
    ["funnel", { run_id: 1, delivered: 1, stages: [] }, "Their last run recorded no candidates, so the row could only be empty. 1 title was delivered."],
    ["funnel", { run_id: 1, delivered: 1, stages: [{ pooled: 1 }] }, "1 candidate recorded, 1 delivered."],
  ])("%s", (id, data, text) => {
    expect(verdictFor(id, data)?.text).toBe(text);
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

describe("Why a title is not in a row", () => {
  it("is not a fault when the title is in their row after all", () => {
    expect(verdictFor("missing", { verdict: "It IS in their row.", in_row: true })).toEqual({
      bad: false,
      text: "It IS in their row.",
    });
  });

  it("is a fault when it is not in their rows", () => {
    expect(verdictFor("missing", { verdict: "Never even suggested.", in_row: false })?.bad).toBe(true);
  });
});
