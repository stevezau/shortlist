/**
 * The run page reports what the run measured about who can see whose rows.
 *
 * Reporting only: `privacy` comes from the run's own stats (`api/runs.py::_run_privacy`). The page's
 * job is to say it without overclaiming — "OK with warnings" only for an OK run that flagged an
 * account, "Not measured" when the run never looked (older runs, dry runs), and never "every row is
 * hidden" off a check that did not run.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RunPrivacyCallout } from "@/components/runs/run-privacy-callout";
import type * as ApiModule from "@/lib/api";
import { RunDetailPage } from "@/pages/run-detail";
import type { RunDetail, RunUserResult } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { makeRun, makeRunUser } from "@/test/support/run-fixtures";

const { getRun, getUsers, getRunLog, listCollections } = vi.hoisted(() => ({
  listCollections: vi.fn(),
  getRun: vi.fn(),
  getUsers: vi.fn(),
  getRunLog: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getRun: (id: number) => getRun(id),
      getUsers: () => getUsers(),
      listCollections: () => listCollections(),
      getRunLog: (id: number) => getRunLog(id),
    },
  };
});

function person(username: string, added: number): RunUserResult {
  return makeRunUser({
    username,
    slug: username,
    display_name: username,
    rows_considered: { picked: "due" },
    duration_ms: 1000,
    breakdown: [
      {
        row_slug: "picked",
        row_title: "Picked for You",
        library_key: "1",
        library_title: "Movies",
        added: Array.from({ length: added }, (_, i) => `${username} title ${i}`),
        removed: [],
        kept: [],
        deleted: [],
        created: false,
        picks: [],
      },
    ],
  });
}

/** The three "could not vouch for" lists on a run that recorded them and named nobody. */
const VOUCHED = { unchecked: [], write_failed: [], left_alone: [] };
/** A run that measured everything and flagged nobody. */
const MEASURED = { can_see_others: [], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED };

/** The Privacy cell's status dot, whose colour is the verdict's tone. */
function privacyDot(summary: HTMLElement): string {
  return within(summary).getByText("Privacy").querySelector("span")?.className ?? "";
}

function run(overrides: Partial<RunDetail> = {}): RunDetail {
  return makeRun({
    id: 7,
    trigger: "schedule",
    started_at: "2026-10-03T02:30:00Z",
    began_at: "2026-10-03T02:30:04Z",
    finished_at: "2026-10-03T02:30:07Z",
    stats: { users_ok: 4, users_error: 0, titles_added: 60, titles_removed: 0 },
    privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED },
    users: [person("sarah", 20), person("mike", 10), person("jess", 20), person("kid", 10)],
    ...overrides,
  });
}

function renderDetail(query = "") {
  renderWithProviders(<RunDetailPage />, { at: `/runs/7${query}`, path: "/runs/:id" });
}

async function strip(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Run summary" });
}

beforeEach(() => {
  getRun.mockReset();
  getUsers.mockResolvedValue([]);
  getRunLog.mockResolvedValue([]);
  listCollections.mockResolvedValue([{ slug: "picked", name: "Picked for You" }]);
});

describe("the run summary's Result", () => {
  it("reads 'OK · 1 warning' when an OK run flagged an account", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED } }));
    renderDetail();

    expect(within(await strip()).getByText("OK · 1 warning")).toBeInTheDocument();
    expect(within(await strip()).getByText(/1 warning/)).toBeInTheDocument();
  });

  it("reads plain OK when the run flagged nobody", async () => {
    getRun.mockResolvedValue(run());
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("OK")).toBeInTheDocument();
  });

  it("reads plain OK when the run did not measure privacy at all", async () => {
    getRun.mockResolvedValue(run({ privacy: null }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("OK")).toBeInTheDocument();
  });

  it("reads plain OK when the enforcement check did not run and nothing else was flagged", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: null, ...VOUCHED } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("OK")).toBeInTheDocument();
  });

  it("keeps the reason beside 'Details below' when an account is flagged and the filter read did not run", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: ["kid"], unreadable_filters: null, filters_not_enforced: null, ...VOUCHED } }));
    renderDetail();

    expect(
      within(await strip()).getByText("Plex’s share filters weren’t read on this run. Details below"),
    ).toBeInTheDocument();
  });
});

describe("the run summary's Privacy cell", () => {
  it("counts the accounts that hide every row and points at the callout that names the one that does not", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("3 of 4 accounts hide every row")).toBeInTheDocument();
    expect(within(summary).getByText("Details below")).toBeInTheDocument();
    expect(within(summary).queryByRole("link")).toBeNull();
  });

  it("says every account hides every row when the run measured and flagged nobody", async () => {
    getRun.mockResolvedValue(run());
    renderDetail();

    expect(within(await strip()).getByText("4 of 4 accounts hide every row")).toBeInTheDocument();
  });

  it("speaks of one account when the run read only one", async () => {
    getRun.mockResolvedValue(run({ privacy: MEASURED, users: run().users.slice(0, 1) }));
    renderDetail();

    expect(within(await strip()).getByText("1 of 1 account hides every row")).toBeInTheDocument();
  });

  it("says 'Not measured' — never a count — when the run did not measure", async () => {
    getRun.mockResolvedValue(run({ privacy: null }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("Not measured")).toBeInTheDocument();
    expect(within(summary).queryByText(/hide every row/)).toBeNull();
  });

  it("says 'Not measured' for a dry run, which builds nothing to hide", async () => {
    getRun.mockResolvedValue(run({ dry_run: true, privacy: null }));
    renderDetail();

    expect(within(await strip()).getByText("Not measured")).toBeInTheDocument();
  });

  it("says there is nothing to check on a run with no accounts", async () => {
    getRun.mockResolvedValue(run({ users: [] }));
    renderDetail();

    expect(within(await strip()).getByText("Nothing to check")).toBeInTheDocument();
  });

  it("still counts when only the enforcement spot-check did not run", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: [], unreadable_filters: [], filters_not_enforced: null, ...VOUCHED } }));
    renderDetail();

    expect(within(await strip()).getByText("4 of 4 accounts hide every row")).toBeInTheDocument();
    expect(
      within(await strip()).getByText("Share filters saved; Plex’s enforcement wasn’t checked"),
    ).toBeInTheDocument();
  });

  it("says 'Not fully measured' — never 'every row' — when Plex's filter read did not run", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: [], unreadable_filters: null, filters_not_enforced: null, ...VOUCHED } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("Not fully measured")).toBeInTheDocument();
    expect(within(summary).queryByText(/hide every row/)).toBeNull();
  });
});

describe("the run summary's Privacy cell, for accounts the run could not vouch for", () => {
  it("never reads green over an account nobody could look through, and names it", async () => {
    getRun.mockResolvedValue(run({ privacy: { ...MEASURED, unchecked: ["kid"] } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("3 of 4 accounts hide every row")).toBeInTheDocument();
    expect(within(summary).getByText("Couldn’t check what kid can see")).toBeInTheDocument();
    expect(privacyDot(summary)).toContain("bg-warning");
  });

  it("never reads green over an account whose hide rules were not saved, and names it", async () => {
    getRun.mockResolvedValue(run({ status: "error", privacy: { ...MEASURED, write_failed: ["mike"] } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("3 of 4 accounts hide every row")).toBeInTheDocument();
    expect(within(summary).getByText("Couldn’t save share filters for mike")).toBeInTheDocument();
    expect(privacyDot(summary)).toContain("bg-warning");
  });

  it("names an account left alone without counting it as hiding or calling it a fault", async () => {
    getRun.mockResolvedValue(run({ privacy: { ...MEASURED, left_alone: ["jess"] } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("3 of 4 accounts hide every row")).toBeInTheDocument();
    expect(within(summary).getByText("You left sharing alone for jess")).toBeInTheDocument();
    expect(privacyDot(summary)).toContain("bg-muted-foreground");
  });

  it("names them beside a flagged account rather than instead of it", async () => {
    getRun.mockResolvedValue(run({ privacy: { ...MEASURED, can_see_others: ["kid"], left_alone: ["jess"] } }));
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("2 of 4 accounts hide every row")).toBeInTheDocument();
    expect(within(summary).getByText(/Details below/)).toBeInTheDocument();
    expect(within(summary).getByText(/You left sharing alone for jess/)).toBeInTheDocument();
  });

  it("says 'Not fully measured' — never a count — on a run that did not record them", async () => {
    getRun.mockResolvedValue(
      run({ privacy: { ...MEASURED, unchecked: null, write_failed: null, left_alone: null } }),
    );
    renderDetail();

    const summary = await strip();
    expect(within(summary).getByText("Not fully measured")).toBeInTheDocument();
    expect(within(summary).getByText("Not every account was checked")).toBeInTheDocument();
    expect(within(summary).queryByText(/hide every row/)).toBeNull();
  });
});

describe("the privacy callout", () => {
  it("names the account that can see other people's rows", async () => {
    getRun.mockResolvedValue(run({ privacy: { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED } }));
    renderDetail();

    const callout = await screen.findByTestId("run-privacy-callout");
    expect(callout).toHaveTextContent("kid’s row was built, but kid can see everyone else’s.");
    expect(within(callout).getByRole("link", { name: /Fix in Privacy/ })).toHaveAttribute("href", "/privacy");
  });

  it("is absent when nothing was measured", async () => {
    getRun.mockResolvedValue(run({ privacy: null }));
    renderDetail();
    await strip();

    expect(screen.queryByTestId("run-privacy-callout")).toBeNull();
  });

  it("is absent when the run measured and flagged nobody", async () => {
    getRun.mockResolvedValue(run());
    renderDetail();
    await strip();

    expect(screen.queryByTestId("run-privacy-callout")).toBeNull();
  });
});

/** The callout on its own, for the sentences each of its three lists writes. */
describe("the privacy callout's sentences", () => {
  function callout(privacy: Partial<NonNullable<RunDetail["privacy"]>>) {
    const failed: RunUserResult = { ...person("jess", 0), status: "error", error: "boom" };
    renderWithProviders(
      <RunPrivacyCallout
        run={run({ privacy: { ...MEASURED, ...privacy }, users: [person("kid", 1), failed] })}
        displayName={(username) => username}
      />,
    );
    return screen.queryByTestId("run-privacy-callout");
  }

  it.each([
    [
      "one unreadable filter",
      { unreadable_filters: ["kid"] },
      "Plex can’t read the share filter on kid, so Shortlist can’t hide rows from that account. A label there has an “&” in its name. Rename it in Plex and the next run hides the rows.",
    ],
    [
      "two unreadable filters",
      { unreadable_filters: ["kid", "mike"] },
      "Plex can’t read the share filter on kid and mike, so Shortlist can’t hide rows from them.",
    ],
    [
      "two accounts that see others",
      { can_see_others: ["kid", "mike"] },
      "kid and mike can see everyone else’s rows. Plex rejects share filters for accounts with a Restriction Profile, so other people’s rows show on their Home.",
    ],
    ["a person whose own row was not built", { can_see_others: ["jess"] }, "jess can see everyone else’s rows."],
  ])("says it for %s", (_, privacy, sentence) => {
    expect(callout(privacy)).toHaveTextContent(sentence);
  });

  it("doesn't say a row was built for someone whose build failed", () => {
    expect(callout({ can_see_others: ["jess"] })).not.toHaveTextContent("row was built");
  });

  it("renders nothing when all three lists are empty", () => {
    expect(callout({})).toBeNull();
  });
});

describe("the people list", () => {
  const FLAGGED = { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED };

  it("lists every person with their new titles and marks the flagged one as not private", async () => {
    getRun.mockResolvedValue(run({ privacy: FLAGGED }));
    renderDetail("?tab=people");

    const list = within(await screen.findByRole("tablist", { name: "People in this run" }));
    expect(list.getAllByRole("tab")).toHaveLength(4);
    const kid = list.getByRole("tab", { name: /kid/ });
    expect(kid).toHaveTextContent("10 new");
    expect(within(kid).getByText("not private")).toBeInTheDocument();
    const sarah = list.getByRole("tab", { name: /sarah/ });
    expect(sarah).toHaveTextContent("20 new");
    expect(within(sarah).queryByText("not private")).toBeNull();
  });

  it("counts the flagged account on the line of a row it was built for", async () => {
    getRun.mockResolvedValue(run({ privacy: FLAGGED }));
    renderDetail();

    expect(await screen.findByRole("button", { name: /Picked for You.*1 not private/ })).toBeInTheDocument();
  });

  it("marks someone whose username is spelled in other letter case, everywhere they are named", async () => {
    // Plex ignores case, and a slug is made from the username without being it.
    const kid = { ...person("Kid", 10), slug: "kid-42" };
    getRun.mockResolvedValue(run({ privacy: FLAGGED, users: [person("sarah", 20), kid] }));
    renderDetail();

    expect(await screen.findByRole("button", { name: /Picked for You.*1 not private/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Kid/ })).toHaveTextContent("not private");
    expect(screen.getByRole("link", { name: /sarah/ })).not.toHaveTextContent("not private");

    await userEvent.click(screen.getByRole("tab", { name: "People" }));

    expect(screen.getByRole("tab", { name: /Kid/ })).toHaveTextContent("not private");
    expect(screen.getByRole("tab", { name: /sarah/ })).not.toHaveTextContent("not private");
  });
});

describe("the privacy callout's names", () => {
  it("shows the display name of a flagged account this run built nothing for", async () => {
    getUsers.mockResolvedValue([{ id: 9, slug: "lounge_tv", username: "Lounge_TV", display_name: "Living room" }]);
    getRun.mockResolvedValue(run({ privacy: { can_see_others: ["lounge_tv"], unreadable_filters: [], filters_not_enforced: [], ...VOUCHED } }));
    renderDetail();

    const callout = await screen.findByTestId("run-privacy-callout");
    expect(await within(callout).findByText(/Living room can see everyone else/)).toBeInTheDocument();
  });
});
