/**
 * "Have an issue?" page.
 *
 * The person driving this page cannot interpret a table, and the maintainer reading the result was
 * never on the call. So the assertions here are about the two things that actually decide whether
 * the feature works: does the page state its finding in a SENTENCE, and does the copy button put
 * the server's block on the clipboard verbatim.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type {
  SupportHealth,
  SupportRows,
  SupportStatus,
  SupportTitleLookup,
} from "@/lib/types";
import { IssuePage } from "@/pages/issue";

const {
  getAsk,
  supportStatus,
  enableSupport,
  disableSupport,
  supportHealth,
  supportTitle,
  supportRows,
  supportLibraries,
  supportPerson,
  getSupportBundle,
  supportSuggestions,
  supportSurfaces,
  supportReadAs,
  supportJobs,
  supportRowSchedule,
  supportClocks,
  supportTimeline,
  supportConnection,
  supportSharing,
  supportDrift,
  supportPick,
  supportMissing,
  supportFunnel,
  supportAi,
  supportSettingsHistory,
  supportErrors,
  supportRecentRuns,
  supportDatabase,
  supportConfig,
} = vi.hoisted(() => ({
  getAsk: vi.fn(),
  supportStatus: vi.fn(),
  enableSupport: vi.fn(),
  disableSupport: vi.fn(),
  supportHealth: vi.fn(),
  supportTitle: vi.fn(),
  supportRows: vi.fn(),
  supportLibraries: vi.fn(),
  supportPerson: vi.fn(),
  getSupportBundle: vi.fn(),
  supportSuggestions: vi.fn(),
  supportSurfaces: vi.fn(),
  supportReadAs: vi.fn(),
  supportJobs: vi.fn(),
  supportRowSchedule: vi.fn(),
  supportClocks: vi.fn(),
  supportTimeline: vi.fn(),
  supportConnection: vi.fn(),
  supportSharing: vi.fn(),
  supportDrift: vi.fn(),
  supportPick: vi.fn(),
  supportMissing: vi.fn(),
  supportFunnel: vi.fn(),
  supportAi: vi.fn(),
  supportSettingsHistory: vi.fn(),
  supportErrors: vi.fn(),
  supportRecentRuns: vi.fn(),
  supportDatabase: vi.fn(),
  supportConfig: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getVersion: () => Promise.reject(new Error("no version")),
      getAsk: () => getAsk(),
      supportStatus: () => supportStatus(),
      enableSupport: () => enableSupport(),
      disableSupport: () => disableSupport(),
      supportHealth: () => supportHealth(),
      supportTitle: (q: string) => supportTitle(q),
      supportReadAs: (user: string, endpoint: string, section: string) =>
        supportReadAs(user, endpoint, section),
      supportRows: () => supportRows(),
      supportLibraries: () => supportLibraries(),
      supportPerson: (slug: string) => supportPerson(slug),
      supportReportZipUrl: () => "/api/support/report.zip",
      getSupportBundle: () => getSupportBundle(),
      supportSuggestions: () => supportSuggestions(),
      supportSurfaces: () => supportSurfaces(),
      supportJobs: () => supportJobs(),
      supportRowSchedule: () => supportRowSchedule(),
      supportClocks: () => supportClocks(),
      supportTimeline: (user: string) => supportTimeline(user),
      supportConnection: () => supportConnection(),
      supportSharing: () => supportSharing(),
      supportDrift: () => supportDrift(),
      supportPick: (user: string, title: string) => supportPick(user, title),
      supportMissing: (user: string, title: string) => supportMissing(user, title),
      supportFunnel: (user: string) => supportFunnel(user),
      supportAi: (user: string) => supportAi(user),
      supportSettingsHistory: () => supportSettingsHistory(),
      supportErrors: () => supportErrors(),
      supportRecentRuns: () => supportRecentRuns(),
      supportDatabase: () => supportDatabase(),
      supportConfig: () => supportConfig(),
    },
  };
});

const ON: SupportStatus = {
  enabled: true,
  expires_at: "2026-08-06T09:00:00+00:00",
  seconds_remaining: 23 * 3600 + 41 * 60,
};
const OFF: SupportStatus = {
  enabled: false,
  expires_at: null,
  seconds_remaining: 0,
};

const HEALTHY: SupportHealth = {
  checks: [
    { name: "Plex server", ok: true, detail: "1.43.3 · 42ms" },
    { name: "Database", ok: true, detail: "head 0059" },
  ],
  text: "=== Shortlist support · health ===\nOK\n=== end ===",
};

const TEACUP_BUG: SupportTitleLookup = {
  query: "Teacup",
  rows: [
    {
      user: "robin_test",
      title: "Teacup",
      tmdb_id: 226637,
      watched_record: false,
      media_type: "show",
      viewed_leaf_count: null,
      leaf_count: null,
      counts_as_watched: false,
      cap_pct: 0,
      cap_source: "global",
      rewatch: false,
      delivered: [
        {
          row: "picked",
          rank: 2,
          library: "TV Shows",
          counts_as_watched: false,
          cap_pct: 0,
          cap_source: "global",
          rewatch: false,
          watched_since_delivery: false,
          problem: true,
        },
      ],
      delivered_before: null,
      problem: true,
    },
  ],
  flagged: ["robin_test"],
  flagged_detail: ["robin_test (Teacup)"],
  capped: false,
  text: "=== Shortlist support · title lookup ===\nPROBLEM\n=== end ===",
};

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <IssuePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The catalogue of every check is folded behind a button that says how many there are. */
async function openAllChecks() {
  await userEvent.click(await screen.findByRole("button", { name: /show all \d+ checks/i }));
}

beforeEach(() => {
  vi.clearAllMocks();
  getAsk.mockResolvedValue({ available: false, provider: "none" });
  supportStatus.mockResolvedValue(ON);
  enableSupport.mockResolvedValue(ON);
  disableSupport.mockResolvedValue(OFF);
  supportHealth.mockResolvedValue(HEALTHY);
  supportRows.mockResolvedValue({
    rows: [],
    global_watched_pct: 0,
    text: "rows",
  } satisfies SupportRows);
  supportLibraries.mockResolvedValue({ libraries: [], error: null, text: "l" });
  supportTitle.mockResolvedValue(TEACUP_BUG);
  // Never answers: the per-person tests only check the request is made.
  supportPerson.mockReturnValue(new Promise(() => {}));
  supportSurfaces.mockResolvedValue({
    rows: [],
    on_owner_home: [],
    on_owner_shelf: [],
    unlabelled: [],
    owner_label: "shortlist_steve",
    error: null,
    text: "surfaces",
  });
  supportJobs.mockResolvedValue({ jobs: [], counts: {}, failed: 0, text: "j" });
  supportRowSchedule.mockResolvedValue({ rows: [], text: "s" });
  supportClocks.mockResolvedValue({
    tz: "Australia/Sydney",
    local_now: "2026-08-13T18:00:00+10:00",
    utc_now: "2026-08-13T08:00:00Z",
    offset_hours: 10,
    scheduled: [{ kind: "sync.users", at: "2026-08-14T03:30:00+10:00" }],
    text: "c",
  });
  supportTimeline.mockResolvedValue({ entries: [], text: "t" });
  supportConnection.mockResolvedValue({ users: [], problems: [], error: null, text: "co" });
  supportSharing.mockResolvedValue({
    accounts: [{ user: "robin_test", slug: "robin_test", missing: [], manage_sharing: true }],
    missing_excludes_for: [],
    missing_excludes_slugs: [],
    rows_on_plex: ["shortlist_robin_test"],
    rows_error: null,
    error: null,
    text: "sh",
  });
  supportDrift.mockResolvedValue({
    ledger_count: 0, plex_count: 0, marked_count: 0, missing_on_plex: [], orphans_on_plex: [], error: null, text: "d",
  });
  supportPick.mockResolvedValue({ picks: [], past: [], text: "p" });
  supportMissing.mockResolvedValue({ run_id: null, verdict: "Never built.", hits: [], text: "m" });
  supportFunnel.mockResolvedValue({ run_id: null, delivered: 0, stages: [], text: "f" });
  supportAi.mockResolvedValue({ provider: "none", run_id: null, llm_tokens: 0, text: "a" });
  supportSettingsHistory.mockResolvedValue({ changes: [], change_after_last_build: false, text: "sh" });
  supportErrors.mockResolvedValue({ lines: [], total_matched: 0, text: "e" });
  supportRecentRuns.mockResolvedValue({ runs: [], text: "r" });
  supportDatabase.mockResolvedValue({ head: "0059", missing_tables: [], text: "db" });
  supportConfig.mockResolvedValue({ settings: [], text: "cf" });
  supportSuggestions.mockResolvedValue({
    people: [
      { slug: "robin_test", display_name: "Chris", enabled: true },
      { slug: "sam_test", display_name: "sam_test", enabled: false },
    ],
    titles: ["Teacup", "Severance"],
  });
});

describe("IssuePage — the mode", () => {
  it("shows every problem while the checks are off, and runs none of them", async () => {
    supportStatus.mockResolvedValue(OFF);
    renderPage();

    expect(await screen.findByRole("heading", { name: /what's the problem/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /rows aren't updating at all/i })).toBeTruthy();
    expect(screen.getByText(/using one switches them on for 24 hours/i)).toBeTruthy();
    // A check asked for now would be refused.
    expect(supportHealth).not.toHaveBeenCalled();
    expect(enableSupport).not.toHaveBeenCalled();
  });

  it("says when the mode will switch itself off, in plain words", async () => {
    renderPage();
    expect(
      await screen.findByText(/the checks are on for another 23h 41m/i),
    ).toBeTruthy();
  });

  it("switches the checks on for the problem picked, and only then runs it", async () => {
    supportStatus.mockResolvedValue(OFF);
    let switchedOn: (status: SupportStatus) => void = () => {};
    enableSupport.mockReturnValue(new Promise<SupportStatus>((resolve) => (switchedOn = resolve)));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /something went wrong/i }));

    expect(await screen.findByRole("status", { name: "Switching on the checks" })).toBeTruthy();
    expect(supportErrors).not.toHaveBeenCalled();

    switchedOn(ON);
    expect(await screen.findByRole("heading", { name: "Logged errors" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Recent runs" })).toBeTruthy();
    expect(await screen.findByText(/the checks are on for/i)).toBeTruthy();
    expect(enableSupport).toHaveBeenCalledTimes(1);
  });

  it("switches them on for a check picked from the full list too", async () => {
    supportStatus.mockResolvedValue(OFF);
    renderPage();
    await openAllChecks();
    await userEvent.click(screen.getByRole("button", { name: /^background jobs/i }));

    expect(await screen.findByRole("heading", { name: "Background jobs" })).toBeTruthy();
    expect(enableSupport).toHaveBeenCalledTimes(1);
  });

  it("asks nothing of the server to open another problem once they are on", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /something went wrong/i }));

    expect(await screen.findByRole("heading", { name: "Logged errors" })).toBeTruthy();
    expect(enableSupport).not.toHaveBeenCalled();
  });

  it("explains a failure to reach the server instead of rendering nothing", async () => {
    supportStatus.mockRejectedValue(new Error("boom"));
    renderPage();
    expect(
      await screen.findByText(/couldn.t reach the shortlist server/i),
    ).toBeTruthy();
  });
});

describe("IssuePage — the title check", () => {
  it("states the finding as a sentence, not just a table", async () => {
    // The whole point: the operator can't read a table, and the maintainer isn't here to read it
    // for them. The verdict has to name the person and say what's wrong.
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Teacup");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    expect(
      await screen.findByText(
        /watched before it was delivered to a row set to show nothing they've watched: robin_test \(Teacup\)/i,
      ),
    ).toBeTruthy();
    expect(supportTitle).toHaveBeenCalledWith("Teacup");
  });

  it("copies the server's block verbatim rather than re-rendering the table", async () => {
    // The copy text is the deliverable, and it is rendered server-side so the format is decided in
    // one place. If the page ever built its own string, this breaks.
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Teacup");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));
    await screen.findByText(/robin_test \(Teacup\)/i);

    // Health has a button of its own, so this one is found in the title check's panel.
    const panel = document.getElementById("issue-check-title")!;
    await userEvent.click(within(panel).getByRole("button", { name: /copy for support/i }));

    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(TEACUP_BUG.text),
    );
  });

  it("says nothing is wrong when nothing is wrong", async () => {
    supportTitle.mockResolvedValue({
      ...TEACUP_BUG,
      flagged: [],
      flagged_detail: [],
      rows: [
        { ...TEACUP_BUG.rows[0]!, problem: false, counts_as_watched: true },
      ],
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Teacup");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    expect(await screen.findByText(/nothing unexpected/i)).toBeTruthy();
  });

  it("tells the person what to do when the title matched nothing", async () => {
    supportTitle.mockResolvedValue({
      query: "Nope",
      rows: [],
      flagged: [],
      flagged_detail: [],
      capped: false,
      text: "No watched record and no delivery for this title, for anyone.",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Nope");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    // The empty state is the SERVER's sentence, shown verbatim — the page never writes its own.
    expect(
      await screen.findByText(/no watched record and no delivery/i),
    ).toBeTruthy();
  });
});

describe("IssuePage — health", () => {
  it("summarises which checks need attention", async () => {
    supportHealth.mockResolvedValue({
      checks: [
        { name: "Plex server", ok: false, detail: "not connected" },
        { name: "Database", ok: true, detail: "head 0059" },
      ],
      text: "t",
    } satisfies SupportHealth);
    renderPage();

    expect(
      await screen.findByText(/1 of 2 checks need attention: plex server/i),
    ).toBeTruthy();
  });

  it("says so plainly when everything is fine", async () => {
    renderPage();
    expect(
      await screen.findByText(/everything shortlist depends on is working/i),
    ).toBeTruthy();
  });
});

describe("IssuePage — sending a long report", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("offers the full file as a download, and says it is working while it builds", async () => {
    // It was a plain `<a download>`, so the browser fetched in silence while the server gathered
    // and zipped the logs — the button looked dead for the several seconds that takes.
    let release: (value: Response) => void = () => {};
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(pending));

    renderPage();
    const button = await screen.findByRole("button", {
      name: /download everything \(with logs\)/i,
    });
    await userEvent.click(button);

    expect(
      await screen.findByRole("button", { name: /Preparing/i }),
    ).toBeTruthy();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("/api/support/report.zip"),
      expect.objectContaining({ credentials: "same-origin" }),
    );
    // String body: a Blob body is rejected by CI's Node ("object.stream is not a function").
    release(
      new Response("zip", { headers: { "content-type": "application/zip" } }),
    );
  });
});

describe("IssuePage — every check is reachable", () => {
  it("lists every check behind one disclosure, not just the shortcuts", async () => {
    // The problem cards are the front door; the rest still have to be reachable, or building
    // them was pointless.
    renderPage();
    await openAllChecks();

    expect(
      screen.getByRole("button", { name: /ask plex directly, as one person/i }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: /why a title is not in a row/i }),
    ).toBeTruthy();
  });

  it("asks for a username before running a per-person check", async () => {
    // Running with an empty name would return every person's data under a heading naming one.
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /one person's recommendations look wrong/i,
      }),
    );

    expect(
      screen.getByRole("button", { name: /^check$/i }).hasAttribute("disabled"),
    ).toBe(true);
    expect(supportPerson).not.toHaveBeenCalled();

    await userEvent.type(screen.getByLabelText(/plex username/i), "robin_test");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    await waitFor(() =>
      expect(supportPerson).toHaveBeenCalledWith("robin_test"),
    );
  });

  it("shows the exact text that will be copied, so a paste holds no surprises", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Teacup");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    expect(await screen.findByText(/this is what/i)).toBeTruthy();
    // The server's block, rendered VERBATIM rather than rebuilt from the JSON. Matched on the
    // node's raw textContent because getByText normalises whitespace, which would hide exactly the
    // line-break differences this assertion exists to pin down.
    const pre = document.querySelector("pre");
    expect(pre?.textContent).toBe(TEACUP_BUG.text);
  });
});

describe("IssuePage — filing the report", () => {
  it("puts the bug link and the diagnostics on the same page as the checks", async () => {
    // They used to be two sidebar buttons, which asked the person to know that a report wants
    // diagnostics attached and that the other button is where they come from.
    renderPage();

    const link = await screen.findByRole("link", {
      name: /report a bug on github/i,
    });
    expect(link.getAttribute("href")).toContain("github.com");
    expect(
      screen.getByRole("button", { name: /copy the summary/i }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: /download everything \(with logs\)/i,
      }),
    ).toBeTruthy();
  });

  it("sends a privacy problem to the private route, not the public bug form", async () => {
    renderPage();

    const link = await screen.findByRole("link", { name: /report it privately/i });
    expect(link).toHaveAttribute("href", "https://github.com/stevezau/shortlist/security/policy");
  });

  it("offers a place to ask, so a question is not filed as a bug", async () => {
    // Everyone who reaches the bottom of this page is stuck; only some of them are looking at a bug.
    // With "Report a bug" as the only button, the rest file one anyway — it is the only door there.
    // Q&A specifically: it is the one answerable category, so an answer marks the thread resolved
    // for the next person searching, which General cannot do.
    renderPage();

    // It names GitHub: "Ask" on its own is Ask Shortlist, which is somewhere else.
    const ask = await screen.findByRole("link", { name: /ask on github/i });
    expect(ask.getAttribute("href")).toBe(
      "https://github.com/stevezau/shortlist/discussions/categories/q-a",
    );
    // NOT the blank new-discussion form: it searches nothing, so it invites a duplicate of a
    // question that already has an accepted answer.
    expect(ask.getAttribute("href")).not.toContain("discussions/new");
    // And the copy has to sort people BEFORE they click, or the second button is decoration.
    expect(screen.getByText(/ask on github if you.re not sure/i)).toBeTruthy();
  });

  it("says what the report masks, what it keeps, and that masking is not a guarantee", async () => {
    // Someone is about to paste this into a public GitHub issue. "No passwords or tokens" was true
    // and misleading — it sat beside a button that publishes, and it said nothing about the fact
    // that the report names every person on the server. The absolute framing was then dropped
    // outright: three separate leaks reached a real report while that sentence was on screen, and a
    // promise the code cannot keep is what gets a report pasted unread.
    renderPage();

    expect(
      await screen.findByText(/passwords, tokens, api keys, ip addresses/i),
    ).toBeTruthy();
    expect(screen.getByText(/masking may miss something/i)).toBeTruthy();
    expect(
      screen.getByText(/review before posting publicly/i),
    ).toBeTruthy();
    expect(
      screen.getByText(/library names, titles and plex usernames/i),
    ).toBeTruthy();
  });

  it("offers no name-hiding toggle, and says so rather than implying one", async () => {
    // Removed at the owner's request (2026-08-06): a person who wants names out can take them out,
    // and a tickbox that governed only the report — not the per-check Copy buttons beside it — read
    // like a page-wide privacy setting it never was. The copy now states plainly that names are in.
    renderPage();

    expect(
      await screen.findByText(/library names, titles and plex usernames/i),
    ).toBeTruthy();
    // The teeth are here: no checkbox means the control is gone from the page. A companion
    // assertion on the download href used to sit below this, and could not fail — the href it read
    // came from this file's own `vi.mock` of `@/lib/api`, where `supportReportZipUrl` is a hardcoded
    // string, so it was checking the mock rather than the page. `api.ts` losing the parameter is
    // what actually matters, and that is a property of the un-mocked module.
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});

describe("IssuePage — the report copy can fail two ways", () => {
  // Ported from the old sidebar button. Both the FETCH (a 500 building the report) and the
  // CLIPBOARD write can fail, and a silently dead button is indistinguishable from success — the
  // person then pastes nothing into their issue and waits for a reply that never makes sense.
  beforeEach(() => {
    getSupportBundle.mockReset();
    Object.assign(navigator, { clipboard: { writeText: vi.fn() } });
  });

  it("copies the report on success", async () => {
    getSupportBundle.mockResolvedValue(
      "=== Shortlist support · full diagnostic ===",
    );
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /copy the summary/i }),
    );

    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
        "=== Shortlist support · full diagnostic ===",
      ),
    );
    expect(await screen.findByText(/paste it into the issue/i)).toBeTruthy();
  });

  it("holds the button while the report is being built, so a second press starts no second report", async () => {
    let finish: (text: string) => void = () => {};
    getSupportBundle.mockReturnValue(new Promise<string>((resolve) => (finish = resolve)));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: /copy the summary/i }));

    const pending = screen.getByRole("button", { name: /building the report/i });
    expect(pending).toBeDisabled();
    finish("report");
    expect(await screen.findByRole("button", { name: /paste it into the issue/i })).toBeEnabled();
    expect(getSupportBundle).toHaveBeenCalledOnce();
  });

  it("says so when the report itself could not be built", async () => {
    getSupportBundle.mockRejectedValue(new Error("500"));
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /copy the summary/i }),
    );

    expect(await screen.findByText(/use the download instead/i)).toBeTruthy();
  });

  it("says so when the browser blocks the clipboard write", async () => {
    getSupportBundle.mockResolvedValue("report");
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
    });
    renderPage();

    await userEvent.click(
      await screen.findByRole("button", { name: /copy the summary/i }),
    );

    expect(await screen.findByText(/use the download instead/i)).toBeTruthy();
  });
});

describe("IssuePage — the inputs help you get them right", () => {
  it("offers the real roster as you type, instead of asking you to remember a username", async () => {
    // A username typed from memory is the commonest way one of these checks comes back empty — and
    // empty is indistinguishable from "nothing is wrong", which is the worst answer a diagnostic
    // can give. Display name is shown as the option LABEL, but the value is the slug, because the
    // slug is what the API takes.
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /one person's recommendations look wrong/i,
      }),
    );

    const input = await screen.findByLabelText(/plex username/i);
    const listId = input.getAttribute("list");
    expect(listId).toBeTruthy();

    await waitFor(() =>
      expect(document.querySelectorAll(`#${listId} option`).length).toBe(2),
    );
    const options = [...document.querySelectorAll(`#${listId} option`)];
    expect(options.map((o) => o.getAttribute("value"))).toEqual([
      "robin_test",
      "sam_test",
    ]);
    expect(options[0]!.textContent).toContain("Chris");
  });

  it("warns before you submit when the name isn't anyone on the server", async () => {
    // Cheaper than a round trip that comes back empty and reads like a finding.
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /one person's recommendations look wrong/i,
      }),
    );
    await userEvent.type(
      await screen.findByLabelText(/plex username/i),
      "Nobody",
    );

    expect(
      await screen.findByText(/no one on this server is called/i),
    ).toBeTruthy();
    expect(supportPerson).not.toHaveBeenCalled();
  });

  it("does not warn while the roster is still loading", async () => {
    // Flagging every name during the fetch would train people to ignore the warning.
    supportSuggestions.mockReturnValue(new Promise(() => {}));
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /one person's recommendations look wrong/i,
      }),
    );
    await userEvent.type(
      await screen.findByLabelText(/plex username/i),
      "anyone",
    );

    expect(screen.queryByText(/no one on this server is called/i)).toBeNull();
  });

  it("offers titles as you type too", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );

    const input = await screen.findByLabelText(/title/i);
    const listId = input.getAttribute("list");
    await waitFor(() =>
      expect(document.querySelectorAll(`#${listId} option`).length).toBe(2),
    );
  });
});

describe("IssuePage — an opened check appears where you clicked", () => {
  it("renders below the full list when opened from the full list", async () => {
    // Reported 2026-08-05: clicking a check in "Show all 19 checks" rendered its panel in the slot
    // ABOVE that list — off-screen upward — so the click looked like it had done nothing at all.
    renderPage();
    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", { name: /ai activity/i }),
    );

    const panel = await screen.findByRole("heading", {
      name: /ai activity/i,
      level: 2,
    });
    const grid = screen.getByRole("button", {
      name: /^hide all \d+ checks$/i,
    });
    // DOCUMENT_POSITION_FOLLOWING: the panel comes after the disclosure in document order.
    expect(
      grid.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("renders directly below the shortcuts when opened from a shortcut", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );

    const panel = await screen.findByRole("heading", {
      name: /watched status of a title/i,
      level: 2,
    });
    const disclosure = screen.getByRole("button", {
      name: /show all \d+ checks/i,
    });
    // The panel sits BEFORE the "show all" disclosure — i.e. next to the cards it was opened from.
    expect(
      disclosure.compareDocumentPosition(panel) &
        Node.DOCUMENT_POSITION_PRECEDING,
    ).toBeTruthy();
  });

  it("closes when the same check is clicked again", async () => {
    renderPage();
    const card = await screen.findByRole("button", {
      name: /keep seeing something/i,
    });
    await userEvent.click(card);
    expect(
      await screen.findByRole("heading", {
        name: /watched status of a title/i,
        level: 2,
      }),
    ).toBeTruthy();

    await userEvent.click(card);

    expect(
      screen.queryByRole("heading", {
        name: /watched status of a title/i,
        level: 2,
      }),
    ).toBeNull();
  });
});

describe("IssuePage — a problem runs every check it promises", () => {
  // Three of the seven cards were writing cheques one check couldn't cash: the blurb named the
  // queue, the schedule AND the clocks, and the wiring opened the queue alone.
  it("opens all three checks behind 'rows aren't updating at all'", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /rows aren't updating at all/i,
      }),
    );

    for (const heading of [
      /background jobs/i,
      /next refresh of each row/i,
      /clocks and schedules/i,
    ]) {
      expect(
        await screen.findByRole("heading", { name: heading, level: 2 }),
      ).toBeTruthy();
    }
  });

  it("does not promise a due row will rebuild when a hold could stop it", async () => {
    // With a hold set, "due" stops meaning "will rebuild": a due row whose owner has watched nothing
    // is held, so the flat promise sends the operator away believing their setting has landed.
    supportRowSchedule.mockResolvedValue({
      rows: [
        {
          slug: "picked",
          enabled: true,
          due: true,
          never_built: false,
          rebuild_every_days: 8,
          idle_hold_days: 30,
        },
      ],
      text: "s",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /rows aren't updating at all/i,
      }),
    );

    expect(
      await screen.findByText(/watched nothing since it was built may still be held/i),
    ).toBeTruthy();
  });

  it("does not mention the hold when it cannot fire", async () => {
    // A hold at or below the cadence never fires, and the support block rendered directly below this
    // verdict says so. Warning about a hold there contradicts the page's own output.
    supportRowSchedule.mockResolvedValue({
      rows: [
        {
          slug: "picked",
          enabled: true,
          due: true,
          never_built: false,
          rebuild_every_days: 30,
          idle_hold_days: 30,
        },
      ],
      text: "s",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /rows aren't updating at all/i,
      }),
    );

    expect(
      await screen.findByText(/next run picks up your changes/i),
    ).toBeTruthy();
    expect(screen.queryByText(/may still be held/i)).not.toBeInTheDocument();
  });

  it("reaches the owner's own Home screen for a row-visibility question", async () => {
    // `sharing` reads the share filters that hide a row from other people. The OWNER has no share
    // filter (plex-safety rule 5), so nothing but the row's own promotion flag keeps someone
    // else's row off their Home — and only `surfaces` can see that. It existed on the server for
    // issue #75 and was wired to nothing, leaving this question answerable in half.
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(
      await screen.findByRole("heading", {
        name: /who can see which rows/i,
        level: 2,
      }),
    ).toBeTruthy();
    expect(
      await screen.findByRole("heading", {
        name: /where each row shows/i,
        level: 2,
      }),
    ).toBeTruthy();
  });

  it("keeps earlier answers on screen when another check is opened", async () => {
    // A bug report takes three or four answers. Opening the second used to destroy the first, so
    // each had to be copied before moving on or it was gone.
    renderPage();
    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", {
        name: /libraries shortlist can see/i,
      }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /settings that applied to each row/i }),
    );

    expect(
      screen.getByRole("heading", {
        name: /libraries shortlist can see/i,
        level: 2,
      }),
    ).toBeTruthy();
    expect(
      screen.getByRole("heading", {
        name: /settings that applied to each row/i,
        level: 2,
      }),
    ).toBeTruthy();
  });
});

describe("IssuePage — reporting without the checks switched on", () => {
  beforeEach(() => {
    supportStatus.mockResolvedValue(OFF);
    getSupportBundle.mockReset().mockResolvedValue("=== the report ===");
    Object.assign(navigator, { clipboard: { writeText: vi.fn() } });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("still offers the GitHub link", async () => {
    // Someone who only wants to file a bug needs nothing switched on.
    renderPage();

    const link = await screen.findByRole("link", {
      name: /report a bug on github/i,
    });
    expect(link.getAttribute("href")).toContain("github.com");
    expect(enableSupport).not.toHaveBeenCalled();
  });

  it("switches the checks on before it reads the summary, which is refused without them", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /copy the summary/i }));

    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith("=== the report ==="));
    expect(enableSupport).toHaveBeenCalledTimes(1);
    expect(enableSupport.mock.invocationCallOrder[0]!).toBeLessThan(getSupportBundle.mock.invocationCallOrder[0]!);
  });

  it("switches the checks on before the download too", async () => {
    const fetched = vi.fn().mockResolvedValue(new Response("zip", { headers: { "content-type": "text/html" } }));
    vi.stubGlobal("fetch", fetched);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /download everything/i }));

    await waitFor(() => expect(fetched).toHaveBeenCalledTimes(1));
    expect(enableSupport.mock.invocationCallOrder[0]!).toBeLessThan(fetched.mock.invocationCallOrder[0]!);
  });

  it("switches them on once for a problem picked and a report asked for together", async () => {
    let switchedOn: (status: SupportStatus) => void = () => {};
    enableSupport.mockReturnValue(new Promise<SupportStatus>((resolve) => (switchedOn = resolve)));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /something went wrong/i }));
    await userEvent.click(screen.getByRole("button", { name: /copy the summary/i }));
    switchedOn(ON);

    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith("=== the report ==="));
    expect(enableSupport).toHaveBeenCalledTimes(1);
  });

  it("stays at the report button when a problem picked earlier opens late", async () => {
    const scrolled: string[] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    try {
      enableSupport.mockRejectedValueOnce(new Error("boom"));
      renderPage();
      await userEvent.click(await screen.findByRole("button", { name: /something went wrong/i }));
      await screen.findByRole("alert");
      await userEvent.click(screen.getByRole("button", { name: /copy the summary/i }));

      expect(await screen.findByRole("heading", { name: "Logged errors" })).toBeTruthy();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(scrolled).toEqual([]);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("reads nothing when they can't be switched on, and says so on the button", async () => {
    enableSupport.mockRejectedValue(new Error("boom"));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /copy the summary/i }));

    expect(await screen.findByText(/use the download instead/i)).toBeTruthy();
    expect(getSupportBundle).not.toHaveBeenCalled();
  });
});

describe("IssuePage — every check states a verdict", () => {
  // The page's own promise is that each check answers in a SENTENCE, because the operator can't
  // read a table and the maintainer isn't there to read it for them. Ten of the checks had no
  // verdict case at all and rendered only the raw copy blob.
  it("says in words what the row settings check found", async () => {
    supportRows.mockResolvedValue({
      rows: [
        { slug: "picked", enabled: true },
        { slug: "faves", enabled: false },
      ],
      global_watched_pct: 0,
      text: "rows",
    });
    renderPage();

    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", { name: /settings that applied to each row/i }),
    );

    expect(await screen.findByText(/1 of 2 rows are on/i)).toBeTruthy();
  });

  it("flags a server where every row is switched off", async () => {
    supportRows.mockResolvedValue({
      rows: [
        { slug: "picked", enabled: false },
        { slug: "faves", enabled: false },
      ],
      global_watched_pct: 0,
      text: "rows",
    });
    renderPage();

    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", { name: /settings that applied to each row/i }),
    );

    expect(
      await screen.findByText(/all 2 rows are switched off/i),
    ).toBeTruthy();
  });
});

describe("IssuePage — the owner's own Home screen", () => {
  it("calls someone else's row on the owner's Home a bug, in words", async () => {
    // An INVARIANT, not a preference: no configuration makes that correct. This is the check the
    // page's highest-stakes question needed and could not reach.
    supportSurfaces.mockResolvedValue({
      rows: [],
      on_owner_home: [
        { title: "✨ Picked for Sarah", label: "shortlist_sarah" },
      ],
      on_owner_shelf: [],
      unlabelled: [],
      owner_label: "shortlist_steve",
      error: null,
      text: "surfaces",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(await screen.findByText(/on your own Home screen/i)).toBeTruthy();
    expect(screen.getByText(/That is wrong/i)).toBeTruthy();
  });

  it("explains the Recommended shelf as a Plex limitation, not a fault", async () => {
    // A CONSEQUENCE: the shelf is one flag per collection and the owner has no filter, so a row
    // shown on friends' library shelves lands on the owner's too. The fix is a setting, not code —
    // colouring it red would send someone hunting a bug that isn't there.
    supportSurfaces.mockResolvedValue({
      rows: [],
      on_owner_home: [],
      on_owner_shelf: [
        { title: "✨ Picked for Sarah", label: "shortlist_sarah" },
      ],
      unlabelled: [],
      owner_label: "shortlist_steve",
      error: null,
      text: "surfaces",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(await screen.findByText(/that is a Plex limitation/i)).toBeTruthy();
  });

  it("says it cannot judge, rather than all clear, when no owner is recorded", async () => {
    const reason = "No owner is recorded yet, so this cannot say whose row is on your Home screen.";
    supportSurfaces.mockResolvedValue({
      rows: [{ title: "✨ Picked for Sarah", label: "shortlist_sarah" }],
      on_owner_home: [],
      on_owner_shelf: [],
      unlabelled: [],
      owner_label: null,
      error: reason,
      text: "surfaces",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /someone can see another person's row/i }),
    );

    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(screen.queryByText(/Every row shows where it should/)).not.toBeInTheDocument();
  });
});

describe("IssuePage — the timeline can be narrowed to one person", () => {
  it("runs without a name, and passes one when given", async () => {
    // The server has always taken a person here; the page hardcoded "" and could never ask for one,
    // so half the endpoint was unreachable.
    renderPage();
    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", { name: /recent activity/i }),
    );

    // The button is live with the field empty — the whole-server timeline is the common case.
    const run = screen.getByRole("button", { name: /^check$/i });
    expect(run.hasAttribute("disabled")).toBe(false);
    await userEvent.click(run);
    await waitFor(() => expect(supportTimeline).toHaveBeenCalledWith(""));

    await userEvent.type(screen.getByLabelText(/plex username/i), "robin_test");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));
    await waitFor(() =>
      expect(supportTimeline).toHaveBeenCalledWith("robin_test"),
    );
  });
});

describe("IssuePage — the surfaces verdict cannot say all-clear over a real finding", () => {
  it("calls an UNLABELLED row what the server calls it: a bug everyone can see", async () => {
    // The worst finding this check has, and the banner was reading straight past it. No `label!=`
    // exclude can hide a row carrying no label, so it is visible to every person on the server —
    // and `sweep_broken_rows` deletes it as an orphan. The server prints "BUG:" in the copy text
    // below; the sentence above it was saying "Every row is showing exactly where it should".
    supportSurfaces.mockResolvedValue({
      rows: [
        {
          title: "✨ Picked for Sarah",
          label: "shortlist_sarah",
          own_home: false,
        },
        {
          title: "✨ Picked for Mike",
          label: "",
          marked: true,
          own_home: false,
        },
      ],
      on_owner_home: [],
      on_owner_shelf: [],
      unlabelled: [{ title: "✨ Picked for Mike", library: "Movies" }],
      owner_label: "shortlist_steve",
      error: null,
      text: "BUG: 1 collection(s) are ours but carry NO label.",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    // Matched on the VERDICT's own wording, not on "carry NO label" — that phrase also appears in
    // the server's copy blob below, which was never the thing at fault here.
    expect(
      await screen.findByText(/Plex cannot hide (it|them) from anyone/i),
    ).toBeTruthy();
    expect(screen.queryByText(/shows where it should/i)).toBeNull();
  });

  it("treats EVERY row reading unlabelled as a failed read, not a server full of leaks", async () => {
    // plex-safety rule 4's own lesson: if not one row reads as labelled, that is a label read that
    // failed. Reporting it as N separate leaks sends someone hunting rows that are probably fine.
    supportSurfaces.mockResolvedValue({
      rows: [
        { title: "A", label: "" },
        { title: "B", label: "" },
      ],
      on_owner_home: [],
      on_owner_shelf: [],
      unlabelled: [{ title: "A" }, { title: "B" }],
      owner_label: "shortlist_steve",
      error: null,
      text: "…",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(
      await screen.findByText(/almost certainly a failed read/i),
    ).toBeTruthy();
  });

  it("refuses to call it clean when the rows could not be read at all", async () => {
    // `owned_row_surfaces` attaches an `error` to a row whose hub read raised and emits NO surface
    // flags for it — so a server where every read failed produced exactly the same empty
    // `on_owner_home` as a server where nothing was wrong. An empty read is not proof (rule 4).
    supportSurfaces.mockResolvedValue({
      rows: [
        { title: "A", label: "shortlist_a", error: "BadRequest: 500" },
        { title: "B", label: "shortlist_b", error: "BadRequest: 500" },
      ],
      on_owner_home: [],
      on_owner_shelf: [],
      unlabelled: [],
      owner_label: "shortlist_steve",
      error: null,
      text: "…",
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(
      await screen.findByText(/could not be read from Plex/i),
    ).toBeTruthy();
    expect(screen.queryByText(/shows where it should/i)).toBeNull();
  });

  it("still says all-clear when the reads succeeded and nothing is wrong", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", {
        name: /someone can see another person's row/i,
      }),
    );

    expect(
      await screen.findByText(/shows where it should/i),
    ).toBeTruthy();
  });
});


it("filters the check catalogue without running a check", async () => {
  supportStatus.mockResolvedValue(ON);
  renderPage();
  await openAllChecks();
  const healthReads = supportHealth.mock.calls.length;
  await userEvent.type(screen.getByRole("searchbox", { name: "Search diagnostic checks" }), "zzznomatch");
  expect(screen.getByText("No checks match that search.")).toBeInTheDocument();
  expect(supportHealth).toHaveBeenCalledTimes(healthReads);

  await userEvent.clear(screen.getByRole("searchbox", { name: "Search diagnostic checks" }));
  await userEvent.type(screen.getByRole("searchbox", { name: "Search diagnostic checks" }), "number of titles");
  expect(screen.getByRole("button", { name: /libraries shortlist can see/i })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /ai activity/i })).toBeNull();
  expect(screen.queryByRole("button", { name: /ask plex directly/i })).toBeNull();
  expect(screen.queryByText("No checks match that search.")).toBeNull();
});

describe("IssuePage — a typed name", () => {
  const openPerson = async () => {
    await userEvent.click(
      await screen.findByRole("button", {
        name: /one person's recommendations look wrong/i,
      }),
    );
    const input = await screen.findByLabelText(/plex username/i);
    await waitFor(() =>
      expect(document.querySelectorAll("datalist option").length).toBe(2),
    );
    return input;
  };

  it("finds the person by display name, ignoring case, and asks by their slug", async () => {
    renderPage();
    await userEvent.type(await openPerson(), "chris");
    expect(screen.queryByText(/on this server is called/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    await waitFor(() => expect(supportPerson).toHaveBeenCalledWith("robin_test"));
  });

  it("takes a Plex username that differs from the name Shortlist files them under", async () => {
    supportSuggestions.mockResolvedValue({
      people: [
        { slug: "robin_test", display_name: "Chris", username: "Robin.Test-TV", enabled: true },
        { slug: "sam_test", display_name: "sam_test", username: "sam_test", enabled: false },
      ],
      titles: [],
    });
    renderPage();
    await userEvent.type(await openPerson(), "robin.test-tv");

    expect(screen.queryByText(/on this server is called/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    await waitFor(() => expect(supportPerson).toHaveBeenCalledWith("robin_test"));
  });

  it("warns when two people share the name", async () => {
    supportSuggestions.mockResolvedValue({
      people: [
        { slug: "robin_test", display_name: "Chris", enabled: true },
        { slug: "chris_b", display_name: "chris", enabled: true },
      ],
      titles: [],
    });
    renderPage();
    await userEvent.type(await openPerson(), "Chris");

    expect(screen.getByText(/more than one person is called/i)).toBeTruthy();
  });
});

describe("IssuePage — asking again", () => {
  it("asks again when Check is pressed with nothing changed", async () => {
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /keep seeing something/i }),
    );
    await userEvent.type(screen.getByLabelText(/title/i), "Teacup");
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));
    await screen.findByText(/robin_test \(Teacup\)/i);
    await userEvent.click(screen.getByRole("button", { name: /^check$/i }));

    await waitFor(() => expect(supportTitle).toHaveBeenCalledTimes(2));
  });

  it("offers Check again on a check that takes no input", async () => {
    supportHealth.mockReturnValue(new Promise(() => {}));
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /a setting i changed/i }),
    );
    const buttons = await screen.findAllByRole("button", { name: /check again/i });
    await userEvent.click(buttons[0]!);

    await waitFor(() => expect(supportRows).toHaveBeenCalledTimes(2));
  });
});

describe("IssuePage — reading as a person", () => {
  it("drops the chosen library when the question changes kind", async () => {
    supportLibraries.mockResolvedValue({
      libraries: [
        { key: "1", title: "Films", type: "movie", tmdb_matched: 1 },
        { key: "2", title: "Series", type: "show", tmdb_matched: 1 },
      ],
      error: null,
      text: "l",
    });
    renderPage();
    await openAllChecks();
    await userEvent.click(
      screen.getByRole("button", { name: /ask plex directly/i }),
    );
    await userEvent.type(screen.getByLabelText(/plex username/i), "robin_test");
    const question = screen.getByLabelText(/what to ask/i);
    await userEvent.selectOptions(question, "watched-movies");
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Library" }),
      "1",
    );
    expect(screen.getByRole("button", { name: /^check$/i })).toBeEnabled();

    await userEvent.selectOptions(question, "watched-shows");

    expect(screen.getByRole("button", { name: /^check$/i })).toBeDisabled();
  });
});

describe("IssuePage — opening a problem", () => {
  it("scrolls once, to the first of its checks", async () => {
    const scrolled: string[] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    try {
      renderPage();
      await userEvent.click(
        await screen.findByRole("button", { name: /rows aren't updating at all/i }),
      );

      await waitFor(() => expect(scrolled).not.toHaveLength(0));
      // Every panel is committed in one render, so any second scroll is queued in the same frame.
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(scrolled).toEqual(["issue-check-jobs"]);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });
});

describe("IssuePage — failures are announced", () => {
  it("alerts when the checks can't be switched on", async () => {
    supportStatus.mockResolvedValue(OFF);
    enableSupport.mockRejectedValue(new Error("boom"));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /rows aren't updating at all/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/switch on the checks/i);
    expect(supportJobs).not.toHaveBeenCalled();
    enableSupport.mockResolvedValue(ON);
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByRole("heading", { name: "Background jobs" })).toBeTruthy();
  });

  it("does not tell you to select the health text, which isn't on screen", async () => {
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockRejectedValue(new Error("blocked")) },
    });
    renderPage();
    await userEvent.click(
      await screen.findByRole("button", { name: /copy for support/i }),
    );

    expect(await screen.findByRole("button", { name: /couldn.t copy/i })).toBeTruthy();
    expect(screen.queryByText(/select the text/i)).toBeNull();
  });
});

describe("IssuePage — a list that could not be read", () => {
  it("says so, offers a retry, and still takes a typed name", async () => {
    supportSuggestions.mockRejectedValue(new Error("network"));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /one person's recommendations look wrong/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t list names and titles.");
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/plex username/i), "robin_test");
    expect(screen.getByRole("button", { name: /^check$/i })).toBeEnabled();
  });
});
