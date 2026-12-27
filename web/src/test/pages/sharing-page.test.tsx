import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { AccountPrivacy, PrivacyStatus, Settings } from "@/lib/types";
import { SharingPage } from "@/pages/sharing";

const { getPrivacyStatus, getSettings, putSettings, startRun, getRuns } = vi.hoisted(() => ({
  getPrivacyStatus: vi.fn(),
  getSettings: vi.fn<() => Promise<Settings>>(),
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
  startRun: vi.fn((_body: unknown) => Promise.resolve({ run_id: 512 })),
  getRuns: vi.fn((): Promise<unknown[]> => Promise.resolve([])),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getPrivacyStatus: () => getPrivacyStatus(),
      getSettings: () => getSettings(),
      putSettings: (values: Settings) => putSettings(values),
      startRun: (body: unknown) => startRun(body),
      getRuns: () => getRuns(),
    },
  };
});

function account(overrides: Partial<AccountPrivacy> = {}): AccountPrivacy {
  return {
    user: "sarah",
    display_name: "Sarah",
    slug: "sarah",
    account_id: 1000,
    user_id: 7,
    user_type: "shared",
    restriction_profile: "",
    manage_sharing: true,
    state: "hiding",
    hides: ["shortlist_mike"],
    should_hide: ["shortlist_mike"],
    missing: [],
    other_conditions: [],
    ...overrides,
  };
}

function status(overrides: Partial<PrivacyStatus> = {}): PrivacyStatus {
  return {
    read_at: "2026-09-05T02:00:00+00:00",
    summary: "clean",
    accounts: [account()],
    rows_on_plex: ["shortlist_mike"],
    snapshots_kept: 2,
    rows_error: null,
    error: null,
    enforcement: {
      measured: true,
      run_id: 418,
      measured_at: "2026-09-05T01:00:00+00:00",
      not_enforced: {},
      unhideable: {},
      unhideable_measured: false,
      unhideable_run_id: null,
      unchecked: null,
      unhideable_measured_at: null,
    },
    ...overrides,
  };
}

describe("an account state this build doesn't know", () => {
  it("reads as not checked, and is not counted as hiding", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({ accounts: [account({ state: "from_a_newer_server" as AccountPrivacy["state"] })] }),
    );
    renderPage();

    expect(await screen.findByText("Not checked")).toBeVisible();
    expect(screen.queryByText(/every other person’s row/)).toBeNull();
  });
});

function Where() {
  return <output aria-label="Address">{useLocation().pathname}</output>;
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/privacy"]}>
        <Routes>
          <Route path="/privacy" element={<SharingPage />} />
          <Route path="/runs/:id" element={<p>Run page</p>} />
        </Routes>
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const UNMEASURED = {
  measured: false,
  run_id: null,
  measured_at: null,
  not_enforced: {},
  unhideable: {},
  unhideable_measured: false,
  unhideable_run_id: null,
  unchecked: null,
  unhideable_measured_at: null,
};

beforeEach(() => {
  getPrivacyStatus.mockReset();
  getPrivacyStatus.mockResolvedValue(status());
  getSettings.mockReset();
  getSettings.mockResolvedValue({});
  putSettings.mockClear();
  startRun.mockClear();
});

describe("the sharing page's four states", () => {
  it.each([
    ["while a run is going", { began_at: "2026-09-05T02:00:00Z", finished_at: null }, true],
    ["but not for one still waiting", { began_at: null, finished_at: null }, false],
    ["nor for a dry run", { began_at: "2026-09-05T02:00:00Z", finished_at: null, dry_run: true }, false],
  ])("says a run is updating the filters %s", async (_when, run, said) => {
    getPrivacyStatus.mockResolvedValue(status());
    getRuns.mockResolvedValue([{ id: 9, dry_run: false, ...run }]);
    renderPage();
    await screen.findByRole("region", { name: /Policy/ });
    await waitFor(() => expect(getRuns).toHaveBeenCalled());
    if (said) expect(await screen.findByText(/is updating the share filters now/)).toBeVisible();
    else expect(screen.queryByText(/is updating the share filters now/)).not.toBeInTheDocument();
    getRuns.mockResolvedValue([]);
  });

  it("shows a skeleton while the read is in flight", () => {
    getPrivacyStatus.mockReturnValue(new Promise(() => {}));

    const { container } = renderPage();

    expect(container.querySelectorAll(".animate-pulse").length).toBeGreaterThan(
      0,
    );
  });

  it("offers a retry when the read fails outright", async () => {
    getPrivacyStatus.mockRejectedValue(new Error("boom"));

    renderPage();

    expect(
      await screen.findByRole("button", { name: /try again/i }),
    ).toBeVisible();
  });

  it("explains an empty roster instead of showing a bare table", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({ accounts: [], rows_on_plex: [] }),
    );

    renderPage();

    expect(await screen.findByText(/no plex accounts to check/i)).toBeVisible();
  });

  it("says there is nothing to hide when no per-person row exists", async () => {
    getPrivacyStatus.mockResolvedValue(status({ rows_on_plex: [] }));

    renderPage();

    expect(await screen.findByText(/no per-person rows exist on plex yet/i)).toBeVisible();
  });

  it("warns that an account Shortlist has not synced yet has no reliable answer", async () => {
    getPrivacyStatus.mockResolvedValue(status({ accounts: [account({ user_id: null })] }));

    renderPage();

    const row = within(await screen.findByRole("list", { name: "Plex accounts" }));
    expect(row.getByText(/shortlist hasn.t synced it yet/i)).toBeVisible();
    expect(row.queryByRole("link", { name: "Sarah" })).toBeNull();
    expect(row.queryByText(/^(Shared|Managed)$/)).toBeNull();
  });

  it("folds a healthy server into one line that opens to names and their rows", async () => {
    renderPage();

    expect(await screen.findByText("1 account hides every other person’s row")).toBeVisible();
    expect(screen.getByText(/read from plex.tv .*\d/i)).toBeVisible();
    expect(screen.queryByRole("link", { name: "Sarah" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    expect(screen.getByRole("link", { name: "Sarah" })).toHaveAttribute("href", "/users/7");
    await userEvent.click(screen.getByRole("button", { name: "Show rows" }));
    expect(screen.getByText("mike’s rows")).toBeVisible();
    expect(screen.getByText("Hidden")).toBeVisible();
  });

  it("puts each account's own row, other people's rows and the owner's view in the right cells", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        rows_on_plex: ["shortlist_mike", "shortlist_sarah"],
        accounts: [
          account({ display_name: "Steve", account_id: 9, state: "owner", user_type: "owner", hides: [], missing: [] }),
          account({ hides: ["shortlist_mike"], should_hide: ["shortlist_mike"] }),
        ],
      }),
    );
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    const sarah = screen.getByRole("link", { name: "Sarah" }).closest("li") as HTMLElement;
    await userEvent.click(within(sarah).getByRole("button", { name: "Show rows" }));
    expect(within(sarah).getByText("Own")).toBeVisible();
    expect(within(sarah).getByText("Hidden")).toBeVisible();
    const steve = screen.getByText("Steve").closest("li") as HTMLElement;
    expect(within(steve).getByText("Sees every row")).toBeVisible();
    // Every cell would read "Sees all", so the owner gets the one-line verdict and no per-row list.
    expect(within(steve).queryByRole("button", { name: /Show each row/ })).toBeNull();
  });
});

describe("what the page refuses to claim", () => {
  it("a failed plex.tv read renders as 'not current', never as hidden", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        error: "TimeoutError: plex.tv timed out",
        accounts: [],
        summary: "unreadable",
      }),
    );

    renderPage();

    expect(await screen.findByText(/nothing below is current/i)).toBeVisible();
    expect(screen.queryByText(/hides all/i)).toBeNull();
  });

  it("a failed PMS row read says there is nothing to check against", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        rows_error: "ConnectionError: PMS down",
        rows_on_plex: [],
        summary: "rows_unknown",
        accounts: [account({ state: "unknown" })],
      }),
    );

    renderPage();

    expect(
      await screen.findByText(/can.t be checked against them/i),
    ).toBeVisible();
    expect(screen.queryByText(/^Hides /i)).toBeNull();
  });

  it("a missing hide rule says what the account sees, in rows, on its own line", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "missing",
        rows_on_plex: ["shortlist_mike", "shortlist_dan"],
        accounts: [
          account({
            state: "missing",
            hides: [],
            missing: ["shortlist_mike", "shortlist_dan"],
            should_hide: ["shortlist_mike", "shortlist_dan"],
          }),
        ],
      }),
    );

    renderPage();

    // An account that sees rows has its per-row cells open without a click.
    expect(await screen.findAllByText("Sees it")).toHaveLength(2);
    expect(screen.getByText("Sees 2 rows that aren’t theirs")).toBeVisible();
    expect(screen.getByText(/missing share filter excludes/i)).toBeVisible();
    expect(screen.getByText(/next run adds them back/i)).toBeVisible();
  });

  it("the owner line explains the Plex limitation instead of showing a fault", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        accounts: [
          account({ display_name: "Steve", state: "owner", user_type: "owner", hides: [], missing: [] }),
          account({ account_id: 2 }),
        ],
      }),
    );

    renderPage();

    expect(await screen.findByText("Sees every row")).toBeVisible();
    expect(screen.queryByText("Plex limit")).toBeNull();
    expect(screen.getByText(/plex has no share to filter for you/i)).toBeVisible();
    expect(screen.queryByText("Your own account sees every row")).toBeNull();
    expect(screen.queryByText(/missing share filter excludes/i)).toBeNull();
  });

  it("a left-alone account reads as a setting, not a failure", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({ accounts: [account({ state: "left_alone", manage_sharing: false, hides: [] })] }),
    );

    renderPage();

    expect(await screen.findByText(/asked shortlist to leave this account.s plex sharing alone/i)).toBeVisible();
    expect(screen.getByText("Left alone")).toBeVisible();
  });

  it("an account Plex can't read a filter for names the fix, and never promises the next run", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "filter_unreadable",
        accounts: [account({ state: "unreadable_filter", hides: [], missing: ["shortlist_mike"] })],
      }),
    );

    renderPage();

    expect(await screen.findByText(/plex can.t read this account.s share filter/i)).toBeVisible();
    expect(screen.getAllByText(/rename/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/next run adds them back/i)).toBeNull();
  });

  it("a parental-profile account is explained once, on its own line, in rows", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "unhideable",
        rows_on_plex: ["shortlist_mike", "shortlist_dan", "shortlist_ann"],
        accounts: [
          account({
            display_name: "kid",
            user: "kid",
            state: "refused_by_plex",
            restriction_profile: "older_kid",
            hides: [],
            missing: ["shortlist_mike", "shortlist_dan", "shortlist_ann"],
          }),
        ],
        // Two libraries per row: the run counts 6 collections for the same 3 rows.
        enforcement: { ...UNMEASURED, unhideable: { kid: [1, 2, 3, 4, 5, 6] }, unhideable_measured: true, unchecked: [], unhideable_run_id: 420 },
      }),
    );

    renderPage();

    const note = await screen.findByText(/plex rejects share filters for restriction profiles/i);
    expect(note).toHaveTextContent("kid can see 3 rows that aren’t theirs");
    expect(note).toHaveTextContent(/clear it in plex/i);
    // The profile reads as its name, and "How →" leads to the page that walks through the fix.
    expect(screen.getByText(/Restriction Profile Older Kid/)).toBeInTheDocument();
    expect(within(note).getByRole("link", { name: /How/ })).toHaveAttribute("href", "/users/7");
    expect(within(screen.getByRole("list", { name: "Plex accounts" })).queryByText(/collection/i)).toBeNull();
    expect(screen.getByText("Sees 3 rows that aren’t theirs")).toBeVisible();
    // The explanation is not repeated in a banner above the grid.
    expect(screen.getAllByText(/restriction profiles/i)).toHaveLength(1);
  });

  it("a stored rule a run saw Plex ignore is not drawn as hidden", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "not_enforced",
        enforcement: { ...UNMEASURED, measured: true, run_id: 419, not_enforced: { sarah: [21] } },
      }),
    );

    renderPage();

    expect(await screen.findByText("Rule stored, not applied")).toBeVisible();
    expect(screen.getByText("1 rule stored, not applied")).toBeVisible();
    expect(screen.queryByText("Hidden")).toBeNull();
    expect(screen.queryByText(/^Hides /i)).toBeNull();
  });

  it("shows the account's own filter conditions, so rule 3's preservation is visible", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({ accounts: [account({ other_conditions: ["filterMovies: label!=Kids"] })] }),
    );

    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    await userEvent.click(screen.getByRole("button", { name: /show their own filters/i }));

    expect(screen.getByText("filterMovies: label!=Kids")).toBeVisible();
  });
});

describe("proof first", () => {
  it("the 'is Plex applying the rules' check sits above the grid, with the Home-only limit once", async () => {
    renderPage();

    const check = await screen.findByRole("region", { name: /plex was applying the share filters when last checked/i });
    const grid = screen.getByRole("heading", { name: "Who sees what" });
    expect(check.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(check).getByText(/but not the collections tab or related shelves/i)).toBeVisible();
    expect(screen.getAllByText(/collections tab/i)).toHaveLength(1);
  });

  it("an unmeasured check says it hasn't been checked, as a warning, not 'all clear'", async () => {
    getPrivacyStatus.mockResolvedValue(status({ enforcement: UNMEASURED }));

    renderPage();

    const headline = await screen.findByText(/not checked recently/i);
    expect(headline.className).toMatch(/warning/);
    expect(screen.queryByText(/plex was applying the/i)).toBeNull();
    expect(screen.getByText("Press Verify now to check.")).toBeVisible();
  });

  it("'Verify now' starts a run — and says so — then opens it", async () => {
    getPrivacyStatus.mockResolvedValue(status({ enforcement: UNMEASURED }));
    renderPage();

    const verify = await screen.findByRole("button", { name: "Verify now" });
    expect(screen.getByText(/verify now runs every row/i)).toBeVisible();
    await userEvent.click(verify);

    await waitFor(() => expect(startRun).toHaveBeenCalledWith({}));
    await waitFor(() => expect(screen.getByLabelText("Address")).toHaveTextContent("/runs/512"));
  });

  it("says when 'Verify now' could not start a run, and stays on the page", async () => {
    getPrivacyStatus.mockResolvedValue(status({ enforcement: UNMEASURED }));
    startRun.mockRejectedValueOnce(new Error("boom"));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Verify now" }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByLabelText("Address")).toHaveTextContent("/privacy");
  });

  it("names the run and when it measured", async () => {
    renderPage();

    expect(await screen.findByText(/checked in run #418/i)).toBeVisible();
    expect(screen.queryByText(/on the accounts checked/i)).toBeNull();
  });

  it("reports an exposure as something to file, and leads the page in red", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "not_enforced",
        accounts: [account({ state: "hiding", missing: [] })],
        enforcement: { ...UNMEASURED, measured: true, run_id: 419, not_enforced: { sarah: [21, 22] } },
      }),
    );

    renderPage();

    const headline = await screen.findByText(/plex is ignoring the share filter/i);
    expect(headline.className).toMatch(/destructive/);
    expect(screen.getByText(/please open an issue/i)).toBeVisible();
  });

  it("a verdict this build doesn't know says so plainly, never green — and keeps the raw code out of the sentence", async () => {
    getPrivacyStatus.mockResolvedValue(status({ summary: "some_future_state" }));

    renderPage();

    const sentence = await screen.findByText(/unrecognised privacy status/i);
    expect(sentence).toBeVisible();
    expect(sentence.textContent).not.toContain("some_future_state");
    expect(screen.getByText("some_future_state").tagName).toBe("CODE");
  });
});

describe("no green headline above an exposure", () => {
  it.each(["missing", "filter_unreadable", "unhideable"])(
    "says in red that accounts are exposed when the verdict is %s, and the check is not drawn green",
    async (summary) => {
      getPrivacyStatus.mockResolvedValue(
        status({
          summary,
          rows_on_plex: ["shortlist_mike"],
          accounts: [account({ state: "missing", hides: [], missing: ["shortlist_mike"] })],
        }),
      );

      renderPage();

      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(/1 account.*(can see|isn.t hiding|not hiding)/i);
      const check = screen.getByRole("region", { name: /plex was applying the share filters when last checked/i });
      expect(check.querySelector(".bg-success")).toBeNull();
    },
  );

  it("keeps the proof panel when plex.tv cannot be read, since it comes from Shortlist's own database", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({ summary: "unreadable", error: "plex.tv timed out", accounts: [] }),
    );

    renderPage();

    expect(await screen.findByRole("region", { name: /plex was applying the share filters when last checked/i })).toBeVisible();
  });
});

describe("the Privacy header", () => {
  it("says what the page reads, and 'Read again' reads it again", async () => {
    renderPage();
    expect(await screen.findByRole("heading", { name: "Privacy", level: 1 })).toBeVisible();
    expect(screen.getByText("Who can see which row on Plex.")).toBeVisible();
    await screen.findByText("Who sees what");
    expect(getPrivacyStatus).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Read again" }));
    await waitFor(() => expect(getPrivacyStatus).toHaveBeenCalledTimes(2));
  });

  it("shows a read-again is working, then the new reading's time", async () => {
    getPrivacyStatus.mockResolvedValueOnce(status({ read_at: "2026-09-12T10:00:05Z" }));
    let answer = (_: PrivacyStatus) => {};
    getPrivacyStatus.mockImplementationOnce(() => new Promise<PrivacyStatus>((resolve) => (answer = resolve)));
    renderPage();
    const before = (await screen.findByText(/^Read from plex.tv/)).textContent;

    const button = screen.getByRole("button", { name: "Read again" });
    await userEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    answer(status({ read_at: "2026-09-12T10:00:42Z" }));

    await waitFor(() => expect(button).toBeEnabled());
    await waitFor(() => expect(screen.getByText(/^Read from plex.tv/).textContent).not.toBe(before));
  });

  it("says a read-again failed", async () => {
    getPrivacyStatus.mockResolvedValueOnce(status()).mockRejectedValueOnce(new Error("boom"));
    renderPage();
    await screen.findByText("Who sees what");

    await userEvent.click(screen.getByRole("button", { name: "Read again" }));

    expect(await screen.findByText(/Couldn’t refresh this/)).toBeVisible();
  });
});

describe("the Policy panel", () => {
  it("carries 'Disabled people see no rows at all' and saves it the moment it is flipped", async () => {
    getSettings.mockResolvedValue({ "privacy.hide_shared_from_disabled": true });
    renderPage();
    const toggle = await screen.findByRole("switch", { name: "Disabled people see no rows at all" });
    expect(toggle).toBeChecked();
    expect(screen.getByText("Disabled people see no rows at all")).toBeVisible();

    await userEvent.click(toggle);

    // Same key and body the Settings → Advanced switch sent before it moved here.
    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "privacy.hide_shared_from_disabled": false }));
    expect(putSettings).toHaveBeenCalledTimes(1);
  });

  it("reads an unset value as on, the server's default", async () => {
    renderPage();
    expect(await screen.findByRole("switch", { name: "Disabled people see no rows at all" })).toBeChecked();
  });

  it("stays reachable when plex.tv cannot be read", async () => {
    getPrivacyStatus.mockRejectedValue(new Error("boom"));
    renderPage();
    expect(await screen.findByRole("switch", { name: "Disabled people see no rows at all" })).toBeVisible();
  });

  it("states the owner's own view when the account list does not", async () => {
    renderPage();
    expect(await screen.findByText("Your own account sees every row")).toBeVisible();
    expect(screen.getByText(/Plex never filters the account that owns the server/)).toBeVisible();
  });
});

describe("the account lines", () => {
  it("names each account's kind beside its name, and only Managed once folded", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        accounts: [
          account({ display_name: "sarah", account_id: 1, state: "left_alone", hides: [] }),
          account({ display_name: "jess", account_id: 2, user_type: "managed" }),
          account({ display_name: "mike", account_id: 3 }),
        ],
      }),
    );
    renderPage();

    const sarah = (await screen.findByRole("link", { name: "sarah" })).closest("li") as HTMLElement;
    expect(within(sarah).getByText("Shared")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    const jess = screen.getByRole("link", { name: "jess" }).closest("li") as HTMLElement;
    expect(within(jess).getByText("Managed")).toBeVisible();
    const mike = screen.getByRole("link", { name: "mike" }).closest("li") as HTMLElement;
    expect(within(mike).queryByText("Shared")).toBeNull();
  });
});

describe("the account list's order and summaries", () => {
  it("puts an account with a problem first, then the others that need saying, then the fold", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "missing",
        rows_on_plex: ["shortlist_mike", "shortlist_dan"],
        accounts: [
          account({ display_name: "Anna", account_id: 1, hides: ["shortlist_mike", "shortlist_dan"] }),
          account({ display_name: "Ben", account_id: 2, state: "left_alone", hides: [] }),
          account({ display_name: "Cara", account_id: 3, state: "missing", hides: [], missing: ["shortlist_mike"] }),
        ],
      }),
    );

    renderPage();

    const list = await screen.findByRole("list", { name: "Plex accounts" });
    expect(within(list).getAllByRole("link").map((link) => link.textContent)).toEqual(["Cara", "Ben"]);
    expect(within(list).getByText("1 account hides every other person’s row")).toBeVisible();
  });

  it("says what each account does with other people's rows, once", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "missing",
        rows_on_plex: ["shortlist_mike", "shortlist_dan", "shortlist_ann"],
        accounts: [
          account({ display_name: "Anna", account_id: 1, hides: ["shortlist_mike", "shortlist_dan", "shortlist_ann"] }),
          account({
            display_name: "Cara",
            account_id: 3,
            state: "missing",
            hides: ["shortlist_ann"],
            missing: ["shortlist_mike", "shortlist_dan"],
          }),
        ],
      }),
    );

    renderPage();

    expect(await screen.findByText("1 account hides every other person’s row")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Anna" })).toBeNull();
    const cara = screen.getByRole("link", { name: "Cara" }).closest("li") as HTMLElement;
    expect(within(cara).getByText("Sees 2 rows that aren’t theirs")).toBeVisible();
    expect(within(cara).queryByText(/hides all/i)).toBeNull();
  });

  it("opens an exposed account's rows by default, non-hidden first, and keeps a clean one's closed", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        summary: "missing",
        rows_on_plex: ["shortlist_mike", "shortlist_dan"],
        accounts: [
          account({ display_name: "Anna", account_id: 1, hides: ["shortlist_mike", "shortlist_dan"] }),
          account({ display_name: "Cara", account_id: 3, state: "missing", hides: ["shortlist_mike"], missing: ["shortlist_dan"] }),
        ],
      }),
    );

    renderPage();

    const cara = (await screen.findByRole("link", { name: "Cara" })).closest("li") as HTMLElement;
    const toggle = within(cara).getByRole("button", { name: "Hide each row (2)" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const cells = within(cara)
      .getAllByRole("listitem")
      .map((item) => item.textContent);
    expect(cells).toEqual(["dan’s rowsSees it", "mike’s rowsHidden"]);

    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    const anna = screen.getByRole("link", { name: "Anna" }).closest("li") as HTMLElement;
    expect(within(anna).getByRole("button", { name: "Show rows" })).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(within(anna).getByRole("button", { name: "Show rows" }));
    expect(within(anna).getAllByText("Hidden")).toHaveLength(2);
  });

  it("never says an account hides everything when one of its rows was not checked", async () => {
    getPrivacyStatus.mockResolvedValue(
      status({
        rows_on_plex: ["shortlist_mike", "shortlist_dan"],
        accounts: [account({ hides: ["shortlist_mike"] })],
      }),
    );

    renderPage();

    expect(await screen.findByText("Hides 1 other row, 1 not checked")).toBeVisible();
    expect(screen.queryByText(/hides all/i)).toBeNull();
  });
});

describe("only the exact clean account folds away", () => {
  const rows = ["shortlist_mike"];
  const FOLD = /hides? every other person’s row/;

  it.each([
    ["has a row nobody checked", { hides: [] }, {}],
    ["was not checked", { state: "unknown" }, {}],
    ["is missing a share filter", { state: "missing", hides: [], missing: rows }, { summary: "missing" }],
    ["has a filter Plex can't read", { state: "unreadable_filter", hides: [], missing: rows }, { summary: "filter_unreadable" }],
    ["is refused by Plex", { state: "refused_by_plex", hides: [], missing: rows, restriction_profile: "teen" }, {}],
    ["is left alone", { state: "left_alone", hides: [] }, {}],
    ["is not synced by Shortlist", { user_id: null }, {}],
    ["has rules Plex is not applying", {}, { summary: "not_enforced", enforcement: { ...UNMEASURED, measured: true, not_enforced: { sarah: [1] } } }],
    ["sits under an unknown verdict", {}, { summary: "some_future_state" }],
    ["was checked against an unreadable row list", { state: "unknown" }, { summary: "rows_unknown", rows_error: "PMS down", rows_on_plex: [] }],
  ])("keeps an account that %s listed in words", async (_name, patch, extra) => {
    getPrivacyStatus.mockResolvedValue(
      status({ rows_on_plex: rows, accounts: [account(patch as Partial<AccountPrivacy>)], ...(extra as Partial<PrivacyStatus>) }),
    );

    renderPage();

    const list = within(await screen.findByRole("list", { name: "Plex accounts" }));
    expect(list.getByText("Sarah")).toBeVisible();
    expect(list.queryByText(FOLD)).toBeNull();
  });

  it("claims nothing while the reading is loading", () => {
    getPrivacyStatus.mockReturnValue(new Promise(() => {}));
    const { container } = renderPage();
    expect(container.querySelectorAll(".animate-pulse").length).toBeGreaterThan(0);
    expect(screen.queryByText(FOLD)).toBeNull();
  });

  it("claims nothing when the read fails", async () => {
    getPrivacyStatus.mockRejectedValue(new Error("boom"));
    renderPage();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByText(FOLD)).toBeNull();
  });
});
