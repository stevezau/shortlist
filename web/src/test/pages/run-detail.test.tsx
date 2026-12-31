import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi, onTestFinished } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { RunDetailPage } from "@/pages/run-detail";
import type { RunLogEntry, RunDetail, RunUserResult } from "@/lib/types";
import { FakeEventSource } from "@/test/support/fake-event-source";
import { renderWithProviders } from "@/test/support/render-app";
import { makeEntry, makePick, makeRun, makeRunUser, person } from "@/test/support/run-fixtures";
import { timeOfDay } from "@/lib/when";

const { getRun, getUsers, getRunLog, getRuns, listCollections, startRun, cancelRun } = vi.hoisted(() => ({
  startRun: vi.fn(),
  cancelRun: vi.fn(),
  // The Rows tab names a row from the collections config. Unmocked, that query never settles and no
  // row finishes rendering — which looks exactly like a row needing to be expanded.
  listCollections: vi.fn(),
  getRun: vi.fn(),
  getUsers: vi.fn(),
  getRunLog: vi.fn(),
  getRuns: vi.fn(),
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
      getRuns: () => getRuns(),
      startRun: (body: unknown) => startRun(body),
      cancelRun: (id: number) => cancelRun(id),
    },
  };
});

// The stubbed EventSource keeps its listeners, so a test can emit a server event and assert on the page's
// reaction.
vi.stubGlobal("EventSource", FakeEventSource);

function run(breakdown: RunUserResult["breakdown"]): RunDetail {
  return makeRun({
    id: 2,
    started_at: "2026-07-15T04:18:00Z",
    began_at: "2026-07-15T04:18:00Z",
    finished_at: "2026-07-15T04:24:00Z",
    stats: { users_ok: 1, users_error: 0, titles_requested: 0 },
    users: [
      makeRunUser({
        username: "Guest",
        slug: "guest",
        display_name: "Guest",
        rows_considered: { picked: "due" },
        exclusions_skipped: [],
        duration_ms: 335000,
        llm_tokens: 5030,
        breakdown,
      }),
    ],
  });
}

/** Open the run page. `query` deep-links a tab (`?tab=log`) or a person (`?user=guest`). */
function renderDetail(query = "") {
  renderWithProviders(<RunDetailPage />, { at: `/runs/2${query}`, path: "/runs/:id" });
}

/** What every test starts from: no people, no log, two configured rows. */
beforeEach(() => {
  getRun.mockReset();
  getUsers.mockReset();
  getRunLog.mockReset();
  startRun.mockReset();
  cancelRun.mockReset();
  getUsers.mockResolvedValue([]);
  getRuns.mockReset();
  getRuns.mockResolvedValue([]);
  listCollections.mockReset();
  listCollections.mockResolvedValue([
    { slug: "picked", name: "✨ {library_name} Picked for You" },
    { slug: "gems", name: "💎 Hidden Gems" },
  ]);
  getRunLog.mockResolvedValue([]);
  FakeEventSource.instances = [];
});

/** The tab the page is on, once it has loaded. */
async function openTab(): Promise<HTMLElement> {
  const tabs = await screen.findByRole("tablist", { name: "Run detail sections" });
  return within(tabs).getByRole("tab", { selected: true });
}

/** A finished run of two people, each with a title in the Picked for You row. */
function pairRun(patch: Partial<RunDetail> = {}): RunDetail {
  const picked = (slug: string) =>
    person(slug, {
      rows_considered: { picked: "due" },
      breakdown: [makeEntry({ picks: [makePick({ title: `${slug}’s film` })] })],
    });
  return makeRun({ id: 2, users: [picked("sarah"), picked("mike")], ...patch });
}

/** A run still going, with these people not finished. The API synthesises a `pending` entry for each. */
function liveRun(slugs: string[], patch: Partial<RunDetail> = {}): RunDetail {
  return makeRun({
    id: 2,
    status: "running",
    finished_at: null,
    stats: { users_ok: 0, users_error: 0, expected_users: slugs.map((slug) => ({ slug })) },
    users: slugs.map((slug) => person(slug, { status: "pending" })),
    ...patch,
  });
}

function logLines(lines: { user: string; stage: string; counts?: RunLogEntry["counts"] }[]): RunLogEntry[] {
  return lines.map((line, seq) => ({ seq, ts: "2026-08-17T03:30:00Z", run_id: 2, counts: {}, ...line }));
}

describe("RunDetailPage — which tab it opens on", () => {
  it.each([
    ["a finished run of several people", pairRun(), "", "Rows"],
    ["a run still going", liveRun(["sarah", "mike"]), "", "People"],
    ["a finished run of one person", run([]), "", "People"],
    [
      "a finished run that recorded no rows",
      makeRun({ id: 2, users: [makeRunUser({ slug: "sarah" }), makeRunUser({ slug: "mike" })] }),
      "",
      "People",
    ],
    ["a link to someone in the run", pairRun(), "?user=mike", "People"],
    ["a link to someone who isn't in the run", pairRun(), "?user=jess", "Rows"],
    ["a tab named beside a person", pairRun(), "?tab=rows&user=mike", "Rows"],
    ["the log named beside a person", pairRun(), "?user=mike&tab=log", "Log"],
    ["a tab name that doesn't exist", pairRun(), "?tab=nope", "Rows"],
  ])("opens %s on the right tab", async (_, detail, query, tab) => {
    getRun.mockResolvedValue(detail);
    renderDetail(query);

    expect(await openTab()).toHaveAccessibleName(tab);
  });

  it("shows the person a link names, not the first in the list", async () => {
    getRun.mockResolvedValue(pairRun());
    renderDetail("?user=sarah");

    expect(await screen.findByRole("tab", { name: /sarah/, selected: true })).toBeInTheDocument();
    expect(screen.getByText("sarah’s film")).toBeInTheDocument();
    expect(screen.queryByText("mike’s film")).not.toBeInTheDocument();
  });

  it("offers no People tab on a run with nobody in it, even when a link asks for it", async () => {
    getRun.mockResolvedValue(makeRun({ id: 2 }));
    renderDetail("?tab=people");

    expect(await openTab()).toHaveAccessibleName("Rows");
    expect(screen.queryByRole("tab", { name: "People" })).not.toBeInTheDocument();
    expect(screen.getByText("The Log tab has what the run recorded.")).toBeInTheDocument();
  });

  it("stays on People when the run finishes while it is open", async () => {
    getRun.mockResolvedValue(liveRun(["sarah", "mike"]));
    renderDetail();
    expect(await openTab()).toHaveAccessibleName("People");

    getRun.mockResolvedValue(pairRun());
    await act(async () => {
      FakeEventSource.instances.at(-1)?.emit("run.finished", { run_id: 2, status: "ok" });
    });

    // The summary is drawn only for a finished run, so the new result has arrived.
    expect(await screen.findByRole("region", { name: "Run summary" })).toBeInTheDocument();
    expect(await openTab()).toHaveAccessibleName("People");
  });
});

/** The page beside what a browser gives it: the address, and Back and Forward. */
function BrowsedRunPage() {
  const navigate = useNavigate();
  return (
    <>
      <output aria-label="Address">{useLocation().search}</output>
      <button onClick={() => void navigate(-1)}>Browser back</button>
      <button onClick={() => void navigate(1)}>Browser forward</button>
      <RunDetailPage />
    </>
  );
}

function renderBrowsed(query = "") {
  renderWithProviders(<BrowsedRunPage />, { at: `/runs/2${query}`, path: "/runs/:id" });
}

const address = () => screen.getByRole("status", { name: "Address" }).textContent;

describe("RunDetailPage — getting about a run", () => {
  /** `pairRun` with a second row, so no row is open to start with. */
  function twoRows(): RunDetail {
    const base = pairRun();
    const users = base.users.map((user) => ({
      ...user,
      rows_considered: { picked: "due", gems: "due" },
      breakdown: [...user.breakdown, makeEntry({ row_slug: "gems", row_title: "💎 Hidden Gems" })],
    }));
    return { ...base, users };
  }

  it("finds the row still open after Back from a person, even once All people was tapped", async () => {
    getRun.mockResolvedValue(twoRows());
    renderBrowsed();
    const row = await screen.findByRole("button", { name: /Hidden Gems/, expanded: false });
    await userEvent.click(row);

    await userEvent.click(screen.getByRole("link", { name: /sarah/ }));
    expect(await openTab()).toHaveAccessibleName("People");
    // Not reached from the list, so there is no list to go back to: the address is replaced.
    await userEvent.click(screen.getByRole("button", { name: "All people" }));
    expect(await openTab()).toHaveAccessibleName("People");
    expect(address()).not.toContain("user=");

    await userEvent.click(screen.getByRole("button", { name: "Browser back" }));

    expect(await openTab()).toHaveAccessibleName("Rows");
    expect(screen.getByRole("button", { name: /Hidden Gems/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /Picked for You/ })).toHaveAttribute("aria-expanded", "false");
  });

  it("goes back in history on All people when the person was opened from the list", async () => {
    getRun.mockResolvedValue(pairRun());
    renderBrowsed("?tab=people");

    await userEvent.click(await screen.findByRole("tab", { name: /sarah/ }));
    expect(address()).toContain("user=sarah");
    await userEvent.click(screen.getByRole("button", { name: "All people" }));
    expect(address()).toBe("?tab=people");

    // Only a step back leaves somewhere to go forward to.
    await userEvent.click(screen.getByRole("button", { name: "Browser forward" }));
    expect(address()).toContain("user=sarah");
  });

  it("still goes back to the list after a look at the log", async () => {
    getRun.mockResolvedValue(pairRun());
    renderBrowsed("?tab=people");
    await userEvent.click(await screen.findByRole("tab", { name: /sarah/ }));

    await userEvent.click(screen.getByRole("tab", { name: "Log" }));
    await userEvent.click(screen.getByRole("tab", { name: "People" }));
    await userEvent.click(screen.getByRole("button", { name: "All people" }));
    expect(address()).toBe("?tab=people");

    // Only a step back leaves somewhere to go forward to.
    await userEvent.click(screen.getByRole("button", { name: "Browser forward" }));
    expect(address()).toContain("user=sarah");
  });

  it("keeps the focus on the tabs when arrowing to People with someone open on a phone", async () => {
    const phone = document.createElement("style");
    phone.textContent = ".hidden { display: none; }";
    document.head.append(phone);
    onTestFinished(() => phone.remove());
    getRun.mockResolvedValue(pairRun());
    renderBrowsed("?tab=log&user=sarah");
    await userEvent.click(await screen.findByRole("tab", { name: "Log" }));

    await userEvent.keyboard("{ArrowLeft}{ArrowLeft}");

    expect(screen.getByRole("tab", { name: "People", selected: true })).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "sarah" })).toBeVisible();
  });

  it("stays on People after All people when a link opened the person", async () => {
    getRun.mockResolvedValue(pairRun());
    renderBrowsed("?user=sarah");

    await userEvent.click(await screen.findByRole("button", { name: "All people" }));

    expect(await openTab()).toHaveAccessibleName("People");
    expect(address()).toBe("?tab=people");
  });

  it("links the person on screen to their own page", async () => {
    getUsers.mockResolvedValue([{ id: 5, slug: "mike", username: "mike", display_name: "mike" }]);
    getRun.mockResolvedValue(pairRun());
    renderDetail("?user=mike");

    expect(await screen.findByRole("link", { name: "mike" })).toHaveAttribute("href", "/users/5");
  });

  it("opens a run of one row on it, and lets it be closed", async () => {
    getRun.mockResolvedValue(pairRun());
    renderDetail();

    const row = await screen.findByRole("button", { name: /Picked for You/ });
    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: /sarah/ })).toBeInTheDocument();

    await userEvent.click(row);

    expect(row).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("link", { name: /sarah/ })).not.toBeInTheDocument();
  });
});

describe("RunDetailPage — one person's result", () => {
  it("says why a person's rows are identical to last night's, above their picks", async () => {
    // The second run of a night redelivers most people unchanged. Without this the panel shows the
    // same titles as the run before it and says nothing, which reads as a run that did nothing
    // rather than one that decided there was nothing to do.
    const detail = run([
      {
        row_slug: "picked",
        row_title: "✨ Picked for You",
        library_key: "1",
        library_title: "Movies",
        added: [],
        removed: [],
        kept: ["Saving Private Ryan"],
        deleted: [],
        created: false,
        picks: [
          {
            rank: 1,
            rating_key: 0,
            title: "Saving Private Ryan",
            reason: "war epic",
            seed_title: "Pressure",
            sources: ["tmdb_similar"],
            affinity: 0.42,
          },
        ],
      },
    ]);
    // Mapped rather than indexed: `noUncheckedIndexedAccess` makes `users[0]` possibly undefined,
    // and this fixture has exactly one person in it.
    detail.users = detail.users.map((user) => ({
      ...user,
      reason:
        "It wasn't any of their rows' night to rebuild, so last run's titles were redelivered unchanged.",
    }));
    getRun.mockResolvedValue(detail);
    renderDetail();

    expect(
      await screen.findByText(/night to rebuild, so last run's titles/),
    ).toBeInTheDocument();
  });
  it("shows one library's picks at a time, with where a title came from behind its name", async () => {
    getRun.mockResolvedValue(
      run([
        makeEntry({
          picks: [
            makePick({
              title: "Saving Private Ryan",
              reason: "war epic",
              seed_title: "Pressure",
              sources: ["tmdb_similar"],
              affinity: 0.42,
            }),
          ],
        }),
        makeEntry({
          library_key: "2",
          library_title: "TV Shows",
          picks: [makePick({ title: "Deadliest Catch", reason: "survival series" })],
        }),
      ]),
    );

    renderDetail();

    const libraries = await screen.findByRole("group", { name: "Library" });
    expect(within(libraries).getByRole("button", { name: "Movies" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("war epic")).toBeInTheDocument();
    expect(screen.queryByText("survival series")).not.toBeInTheDocument();
    expect(screen.queryByText(/loosely related/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Saving Private Ryan/ }));
    expect(screen.getByText(/loosely related/i)).toBeInTheDocument();

    await userEvent.click(within(libraries).getByRole("button", { name: "TV Shows" }));
    expect(screen.getByText("survival series")).toBeInTheDocument();
    expect(screen.queryByText("war epic")).not.toBeInTheDocument();
  });

  it("shows the finished-run stats as at-a-glance tiles", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 2,
      users_error: 1,
      titles_added: 5,
      titles_removed: 3,
      titles_requested: 4,
      llm_tokens: 377428,
      llm_tokens_by_step: { curate: 251295, llm_web: 126133 },
      exa_searches: 46,
    };
    getRun.mockResolvedValue(r);

    renderDetail();

    const summary = within(await screen.findByRole("region", { name: "Run summary" }));
    // Duration is computed from began_at → finished_at (04:18 → 04:24 = 6 minutes).
    expect(summary.getByText("6m 0s")).toBeInTheDocument();
    expect(summary.getByText(`Started ${timeOfDay("2026-07-15T04:18:00Z")}`)).toBeInTheDocument();
    expect(summary.getByText("1 failed")).toBeInTheDocument();
    expect(summary.getByText("Title changes").parentElement).toHaveTextContent("+5 / −3");
    expect(summary.getByText("377,428")).toBeInTheDocument();
    expect(summary.getByText("AI tokens").closest("[title]")?.getAttribute("title")).toMatch(/final picks 251,295/);
    expect(summary.getByText("Web searches")).toBeInTheDocument();
    expect(summary.getByText("46")).toBeInTheDocument();
  });

  it("shows cache hits so a fully-cached run doesn't look like the source did nothing", async () => {
    // The bug that misread a large production server run: a warm shared cache means almost nothing is billed, so the
    // tile read a bare "1" and looked broken. It must show what the cache served, not just the bill.
    const r = run([]);
    r.stats = {
      users_ok: 47,
      users_error: 0,
      titles_requested: 0,
      llm_tokens: 691422,
      // 7, not 1: the Rows-built tile also renders a small integer, and "1" appearing twice made
      // this assertion ambiguous rather than wrong.
      exa_searches: 7,
      exa_cache_hits: 793,
    };
    getRun.mockResolvedValue(r);

    renderDetail();

    const summary = within(await screen.findByRole("region", { name: "Run summary" }));
    expect(summary.getByText("Web searches")).toBeInTheDocument();
    expect(summary.getByText("7")).toBeInTheDocument(); // actually searched
    expect(summary.getByText(/793 more from cache/)).toBeInTheDocument();
  });

  it("hides the AI/Exa tiles and says nothing under People on a clean AI-free run", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 3,
      users_error: 0,
      titles_added: 0,
      titles_removed: 0,
      titles_requested: 0,
      llm_tokens: 0,
      exa_searches: 0,
    };
    getRun.mockResolvedValue(r);
    renderDetail();

    const summary = within(await screen.findByRole("region", { name: "Run summary" }));
    expect(summary.getByText("People").parentElement?.textContent).toBe("People3");
    // No AI this run → those tiles don't render at all (0-value tiles would be noise).
    expect(summary.queryByText("AI tokens")).not.toBeInTheDocument();
    expect(summary.queryByText("Web searches")).not.toBeInTheDocument();
  });

  it("names a row as the SELECTED library had it, without repeating the library", async () => {
    // A row named after a title they watched is called something else in each library.
    listCollections.mockResolvedValue([{ slug: "picked", name: "{library_name} because you watched {top_seed}" }]);
    getRun.mockResolvedValue(
      run([
        makeEntry({ row_title: "Movies because you watched Heat" }),
        makeEntry({ row_title: "TV Shows because you watched Fargo", library_key: "2", library_title: "TV Shows" }),
      ]),
    );

    renderDetail();

    expect(await screen.findByRole("heading", { level: 3, name: "Because you watched Heat" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "TV Shows" }));
    expect(screen.getByRole("heading", { level: 3, name: "Because you watched Fargo" })).toBeInTheDocument();
  });

  it("gives each row its own chip and shows that row's titles", async () => {
    getRun.mockResolvedValue(
      run([
        makeEntry({ picks: [makePick({ title: "Alien" })] }),
        makeEntry({ row_slug: "gems", row_title: "💎 Hidden Gems", picks: [makePick({ title: "Brick" })] }),
      ]),
    );

    renderDetail();

    const rows = await screen.findByRole("group", { name: "Row" });
    expect(within(rows).getAllByRole("button")).toHaveLength(2);
    expect(screen.getByText("Alien")).toBeInTheDocument();
    expect(screen.queryByText("Brick")).not.toBeInTheDocument();

    await userEvent.click(within(rows).getByRole("button", { name: "💎 Hidden Gems" }));
    expect(screen.getByText("Brick")).toBeInTheDocument();
    expect(screen.queryByText("Alien")).not.toBeInTheDocument();
  });

  it("shows the run's activity log, seeded from the server buffer", async () => {
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([
      {
        seq: 0,
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "guest",
        stage: "curating",
        counts: { candidates: 120 },
      },
    ]);

    renderDetail("?tab=log");

    // The stage renders with its human label + the count detail.
    expect(await screen.findByText(/choosing titles/)).toBeInTheDocument();
    expect(screen.getByText(/120 candidates/)).toBeInTheDocument();
  });

  it("filters the log down to Plex writes, and says what it hid", async () => {
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([
      {
        seq: 0,
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "guest",
        stage: "curating",
        counts: {},
      },
      {
        seq: 1,
        ts: "2026-07-15T04:18:06Z",
        run_id: 2,
        user: "Shortlist",
        stage: "filters",
        counts: { done: 2, total: 5 },
      },
    ]);

    renderDetail("?tab=log");
    await screen.findByText(/choosing titles/);

    await userEvent.click(screen.getByRole("button", { name: "Plex writes" }));

    // Scoped to the log box: the phase timeline above it is always on now, and it names the same
    // phases — so an unscoped query matches both and proves nothing about the filter.
    const log = within(screen.getByRole("log", { name: /Run activity log/i }));
    expect(log.getByText(/merging share filters/)).toBeInTheDocument();
    expect(log.queryByText(/choosing titles/)).toBeNull();
    expect(screen.getByText("1 of 2 lines")).toBeInTheDocument();
  });

  it("explains an empty log rather than implying the feature is broken", async () => {
    // A run from before activity logs were stored has an empty tab through no fault of its own.
    getRun.mockResolvedValue(run([]));
    getRunLog.mockResolvedValue([]);

    renderDetail("?tab=log");

    expect(
      await screen.findByText(/No activity recorded for this run/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Older runs have no stored log/i),
    ).toBeInTheDocument();
  });

  it("shows an error with retry when the log fetch fails, instead of reading as 'no log'", async () => {
    // A failed GET /runs/:id/log must not look like a run that has no log: the "No activity
    // recorded" empty state offers no way to retry.
    getRun.mockResolvedValue(run([]));
    getRunLog.mockRejectedValue(new Error("network error"));

    renderDetail("?tab=log");

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText(/No activity recorded for this run/i)).toBeNull();
    expect(
      screen.getByRole("button", { name: /Try again/i }),
    ).toBeInTheDocument();
  });

  it("names the phase a still-running run is actually in", async () => {
    // The complaint this whole tab exists for: every person shows "done" and the run still says
    // running, with nothing anywhere saying what it is doing.
    getRun.mockResolvedValue({
      ...run([]),
      finished_at: null,
      status: "running",
    });
    getRunLog.mockResolvedValue([
      {
        seq: 0,
        ts: "2026-07-15T04:18:05Z",
        run_id: 2,
        user: "Shortlist",
        stage: "converging",
        counts: {},
      },
    ]);

    renderDetail();

    expect(await screen.findByText(/Finishing up/)).toBeInTheDocument();
    // Named by the header's phase line and by the live-progress card.
    expect(
      screen.getAllByText("Checking for stranded rows").length,
    ).toBeGreaterThan(0);
  });

  it("counts people mid-run instead of claiming a run 1-of-3 in is finishing up", async () => {
    // Run #10 (2026-08-17): the header read "Finishing up · getting ready: reading your libraries"
    // while the list beside it read "9 of 46 people done". `preparing` is the newest SERVER
    // line for the whole per-user stretch, so reading back to it reported the index build long
    // after it ended — under a lead-in that said the run was nearly over.
    const base = liveRun(["guest", "sarah", "mike"]);
    // One person's result is in; the other two are still `pending`.
    getRun.mockResolvedValue({ ...base, users: [{ ...base.users[0]!, status: "ok" }, ...base.users.slice(1)] });
    getRunLog.mockResolvedValue(
      logLines([
        { user: "guest", stage: "queued" },
        { user: "sarah", stage: "queued" },
        { user: "mike", stage: "queued" },
        { user: "Shortlist", stage: "preparing" },
        // Neither of these is a person: the index narrates under the section title and a shared row
        // under `shared_<row>`. Counting log subjects made them two extra people.
        { user: "Movies", stage: "indexed" },
        { user: "shared_popular", stage: "delivering" },
        { user: "guest", stage: "done" },
        { user: "sarah", stage: "curating" },
      ]),
    );

    renderDetail();

    const card = await screen.findByRole("region", { name: "Live run progress" });
    expect(await within(card).findByTestId("live-done")).toHaveTextContent("1 of 3 people");
    expect(within(card).getByRole("heading", { name: "Building rows" })).toBeVisible();
    expect(within(card).getByTestId("live-working")).toHaveTextContent("Working now1");
    const list = within(screen.getByRole("tablist", { name: "People in this run" }));
    expect(list.getByText("Working now")).toHaveTextContent("Working now 1");
    // The heading is followed by the people under it.
    expect(list.getByText("Working now").nextElementSibling).toHaveTextContent("sarah");
    expect(screen.queryByText(/Finishing up/)).toBeNull();
  });

  /** A run mid-flight with sarah not finished yet, whose latest live-log line is `line`. */
  function sarahMidRun(line: { stage: string; counts: RunLogEntry["counts"] }) {
    getRun.mockResolvedValue(liveRun(["sarah"]));
    getRunLog.mockResolvedValue(logLines([{ user: "sarah", ...line }]));
  }

  it("tells you what a person's row is getting while it is being written", async () => {
    // An in-place update on a big library can run for minutes when it removes several titles.
    // "writing the row to Plex" alone could not say whether that was a new row or ten titles being
    // swapped, so the panel reads the pending change off the live log.
    sarahMidRun({
      stage: "delivering",
      counts: { row: "Picked", library: "TV Shows", adding: 10, removing: 3 },
    });

    renderDetail();

    const steps = await screen.findByRole("list", { name: "sarah’s progress" });
    const active = within(steps)
      .getAllByRole("listitem")
      .find((step) => step.getAttribute("aria-current") === "step");
    expect(active).toHaveTextContent("Write the row to Plex");
    expect(active).toHaveTextContent("Writing to TV Shows");
    expect(screen.getByRole("list", { name: "Rows so far" })).toHaveTextContent(
      "PickedWriting to TV Shows: adding 10 titles, removing 3 titles",
    );
    expect(screen.getByText(/removing several titles from a row can take a few minutes/)).toBeInTheDocument();
  });

  it("names only the row for a person's other stages", async () => {
    // The counts are shown for a row's pending write only. Earlier stages' tallies are noise in a
    // one-line status; the full detail is in the run log.
    sarahMidRun({ stage: "curating", counts: { candidates: 160, row: "Picked" } });

    renderDetail();

    const steps = await screen.findByRole("list", { name: "sarah’s progress" });
    const active = within(steps)
      .getAllByRole("listitem")
      .find((step) => step.getAttribute("aria-current") === "step");
    expect(active).toHaveTextContent("Choose titles");
    expect(active).not.toHaveTextContent("160");
    expect(screen.getByRole("list", { name: "Rows so far" })).toHaveTextContent("PickedChoosing from 160 candidates");
    expect(screen.getByText("Their titles show here once all their rows are built.")).toBeInTheDocument();
    expect(screen.queryByText(/^Took /)).not.toBeInTheDocument();
  });

  it("says under each name in the list what the run is doing for them", async () => {
    // "43 of 46 people done" with "sam — writing the row to Plex" for minutes: neither said which
    // library, or whether it was waiting on someone else.
    getRun.mockResolvedValue(liveRun(["sam", "mike", "jess"]));
    getRunLog.mockResolvedValue(
      logLines([
        { user: "sam", stage: "queued" },
        { user: "mike", stage: "queued" },
        { user: "jess", stage: "queued" },
        { user: "mike", stage: "delivering", counts: { row: "Picked", picks: 20 } },
        { user: "sam", stage: "delivering", counts: { row: "Picked", library: "TV Shows", adding: 3, removing: 2 } },
      ]),
    );

    renderDetail();

    const list = within(await screen.findByRole("tablist", { name: "People in this run" }));
    await waitFor(() => expect(list.getByRole("tab", { name: /sam/ })).toHaveTextContent("Writing to TV Shows"));
    expect(list.getByRole("tab", { name: /mike/ })).toHaveTextContent("Waiting for Plex");
    expect(list.getByText("Working now")).toHaveTextContent("Working now 2");
    expect(list.getByText("Waiting")).toHaveTextContent("Waiting 1");
  });

  it("calls someone it never got to 'Not reached' once the run has stopped, not waiting", async () => {
    const base = liveRun(["sam", "mike"], { status: "aborted", finished_at: "2026-08-17T03:40:00Z" });
    getRun.mockResolvedValue({ ...base, users: [base.users[0]!, { ...base.users[1]!, status: "ok" }] });
    getRunLog.mockResolvedValue(logLines([{ user: "sam", stage: "curating" }]));

    renderDetail("?user=sam");

    expect(await screen.findByText("The run stopped before it got to them.")).toBeVisible();
    const list = within(screen.getByRole("tablist", { name: "People in this run" }));
    expect(list.getByText("Not reached")).toHaveTextContent("Not reached 1");
    expect(list.queryByText("Waiting")).not.toBeInTheDocument();
    expect(list.queryByText("Working now")).not.toBeInTheDocument();
  });

  it("falls back to the flat pick list for legacy runs with no breakdown", async () => {
    // A legacy run has no per-library breakdown, but its picks still render as a plain list.
    getRun.mockResolvedValue({
      ...run([]),
      users: [
        {
          username: "Guest",
          display_name: "Guest",
          slug: "guest",
          rows_considered: { picked: "due" },
          exclusions_skipped: [],
          status: "ok",
          error: null,
          shareable_error: null,
          reason: null,
          duration_ms: 1000,
          llm_tokens: 0,
          llm_tokens_by_step: {},
          exa_searches: 0,
          has_trace: false,
          diff: {},
          // A legacy run predates per-row cost measurement — "not recorded", never 0s.
          cost: null,
          picks: [
            {
              rank: 1,
              rating_key: 0,
              title: "Old Title",
              reason: "legacy",
              seed_title: null,
              sources: [],
              affinity: null,
            },
          ],
          breakdown: [],
        },
      ],
    } as RunDetail);

    renderDetail();

    expect((await screen.findAllByText("Old Title"))[0]).toBeInTheDocument();
  });
});

function skippedUser(username: string, i: number) {
  return {
    username,
    slug: username,
    rows_considered: { picked: "due" },
    exclusions_skipped: [],
    status: "skipped",
    error: null,
    reason: "There are no per-person rows to build.",
    duration_ms: 0,
    llm_tokens: 0,
    diff: {},
    picks: [],
    breakdown: [],
    id: i,
  };
}

describe("RunDetail — a skipped person is not a success", () => {
  it("groups skipped apart from succeeded when a run has all three outcomes", async () => {
    // The same "count says success, row says skipped" bug, one level down: grouping on
    // `error === null` put skipped people under the "Succeeded" heading.
    const r = run([]);
    r.stats = {
      users_ok: 1,
      users_error: 1,
      users_skipped: 1,
      titles_requested: 0,
    };
    r.users = [
      { ...skippedUser("sarah", 1), status: "ok", reason: null },
      {
        ...skippedUser("mike", 2),
        error: "boom",
        status: "error",
        reason: null,
      },
      skippedUser("jess", 3),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("?tab=people");

    const list = await screen.findByRole("tablist", { name: "People in this run" });
    expect(list.textContent).toMatch(/^Failed 1mike.*Done 1sarah.*Skipped 1jess/);
  });

  it("counts everyone as skipped, not as a success, when all were skipped", async () => {
    // The contradiction this fixes: three rows badged "Skipped" under a header reading
    // "3 · all succeeded", because the stats only ever counted error vs non-error.
    const r = run([]);
    r.stats = {
      users_ok: 0,
      users_error: 0,
      users_skipped: 3,
      titles_requested: 0,
    };
    r.users = ["sarah", "mike", "jess"].map((u, i) =>
      skippedUser(u, i),
    ) as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    const summary = within(await screen.findByRole("region", { name: "Run summary" }));
    expect(summary.getByText("People").parentElement?.textContent).toBe("People03 skipped");
  });

  it("explains a skip on the person's own panel too", async () => {
    const r = run([]);
    r.stats = {
      users_ok: 0,
      users_error: 0,
      users_skipped: 3,
      titles_requested: 0,
    };
    r.users = ["sarah", "mike", "jess"].map((u, i) =>
      skippedUser(u, i),
    ) as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail("?tab=people");

    // The person panel explains WHY rather than leaving them on "Working on this person…".
    expect(
      await screen.findByText(/no per-person rows to build/i),
    ).toBeInTheDocument();
  });

  it("does not report 'no changes' for a cold-start person whose row was skipped", async () => {
    // A cold-skipped person is status `cold_start` with no picks and no breakdown — which read as
    // "No changes — this person's rows were already up to date" on the one screen whose job is
    // "what changed at 03:31", on a run that had just DELETED their collection.
    const r = run([]);
    r.stats = {
      users_ok: 1,
      users_error: 0,
      users_skipped: 0,
      titles_requested: 0,
    };
    r.users = [
      {
        ...skippedUser("jess", 1),
        status: "cold_start",
        reason:
          "Not enough watch history yet — 0 of 10 titles. The row due in this run is set to build nothing until then, so 1 already on Plex was removed.",
      },
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    expect(
      await screen.findByText(/not enough watch history yet/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/already up to date/i)).toBeNull();
  });
});

describe("RunDetail — shows the display name, not the bare username", () => {
  it("renders display_name (Tautulli/nickname) instead of the Plex login when present", async () => {
    // The runs view showed the raw Plex username even after a friendly name was synced — because
    // the endpoint only emitted `username`. It now carries display_name (nickname → Tautulli →
    // username); the row must render that, keeping `username` only for the avatar + search.
    const r = run([]);
    r.stats = { users_ok: 1, users_error: 0, titles_requested: 0 };
    r.users = [
      {
        ...skippedUser("guest", 1),
        status: "ok",
        reason: null,
        display_name: "Alex - Sam's Mate",
      },
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    // The name now appears in both the user sidebar row and the panel header (the sidebar shows
    // even for a single user), so assert it's present rather than unique — the point is the bare
    // Plex login "guest" never renders as text (it's kept only for the avatar + search).
    expect(
      (await screen.findAllByText("Alex - Sam's Mate")).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText("guest")).toBeNull();
  });
});

describe("RunDetail — a failed run says why", () => {
  it("explains a refused share filter instead of showing a bare 'Failed'", async () => {
    // The reason was always recorded, but lived only in stats.error which nothing rendered — so a
    // beta user with this exact failure had to read container logs to find out (issue #1).
    const r = run([]);
    r.status = "error";
    r.error = "privacy sync for alex: RuntimeError: plex.tv rejected…";
    r.promotion_blockers = [
      "alex (plex account 12345): plex.tv rejected the share-filter update for account 12345: HTTP 400",
    ];
    getRun.mockResolvedValue(r);

    renderDetail();

    expect(
      await screen.findByText(/Plex wouldn’t accept a share filter/i),
    ).toBeInTheDocument();
    // The operator needs the account and the status, not a euphemism.
    expect(screen.getByText(/HTTP 400/)).toBeInTheDocument();
    expect(screen.getByText(/plex account 12345/)).toBeInTheDocument();
    // …and the People tile must not call it a clean sweep.
    expect(screen.getByText("built, but not promoted")).toBeInTheDocument();
  });

  it("stays quiet on a clean run", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();
    // The tiles only render once a run has finished — wait for one, then assert no alarm.
    expect(await screen.findByRole("region", { name: "Run summary" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

function failedUser(username: string, error: string) {
  return {
    username,
    slug: username,
    rows_considered: { picked: "due" },
    exclusions_skipped: [],
    status: "error",
    error,
    reason: null,
    duration_ms: 0,
    llm_tokens: 0,
    diff: {},
    picks: [],
    breakdown: [],
  };
}

describe("RunDetail — 'N people failed with the same problem'", () => {
  it("claims commonality for two people who hit the SAME recognised error class", async () => {
    const r = run([]);
    r.stats = { users_ok: 0, users_error: 3, titles_requested: 0 };
    r.users = [
      failedUser("sarah", "HTTP 500 while updating collection 12"),
      failedUser("mike", "HTTP 500 while updating collection 99"),
      failedUser("amy", "connection refused to 10.0.0.5:32400"),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    // Scoped to the banner itself: the selected (first) failed person's own panel repeats the same
    // friendly sentence below it, so an unscoped query matches both and proves nothing about the
    // banner specifically.
    const commonLine = await screen.findByText(
      /people failed with the same problem/i,
    );
    const banner = commonLine.closest('[role="alert"]') as HTMLElement;
    expect(banner).toHaveTextContent(/2 people failed with the same problem/i);
    expect(banner).toHaveTextContent(/500 error/i);
  });

  it("does NOT claim commonality for two people with different unrecognised errors", async () => {
    // The bug: errorBucket used to be a pure alias of friendlyError, which returns one generic
    // sentence for anything unrecognised — so these two unrelated failures bucketed together and
    // the page asserted they were "the same problem", which was false.
    const r = run([]);
    r.stats = { users_ok: 0, users_error: 2, titles_requested: 0 };
    r.users = [
      failedUser("sarah", "KeyError: 'ratingKey'"),
      failedUser("mike", "AttributeError: NoneType has no attribute 'guid'"),
    ] as unknown as RunDetail["users"];
    getRun.mockResolvedValue(r);

    renderDetail();

    await openTab();
    expect(screen.queryByText(/failed with the same problem/i)).toBeNull();
  });
});

describe("RunDetail — where the phase breakdown lives", () => {
  beforeEach(() => {
    // Real TAIL_STAGES with a gap between them — the breakdown renders nothing without them.
    getRunLog.mockResolvedValue([
      {
        seq: 1,
        ts: "2026-07-30T03:30:00Z",
        level: "info",
        message: "run · Shortlist · users_done",
        stage: "users_done",
      },
      {
        seq: 2,
        ts: "2026-07-30T03:30:30Z",
        level: "info",
        message: "run · Shortlist · ordering",
        stage: "ordering",
      },
      {
        seq: 3,
        ts: "2026-07-30T03:32:00Z",
        level: "info",
        message: "run · Shortlist · finished",
        stage: "finished",
      },
    ] as unknown as RunLogEntry[]);
  });

  it("shows the headline tiles, not the phase breakdown, outside the Log tab", async () => {
    // The tiles are the run's summary. "Where the time went" is read off the log's own timings and
    // answers a question you're asking while reading the log — not while reading the rows.
    getRun.mockResolvedValue(run([]));

    renderDetail();

    expect(await screen.findByRole("region", { name: "Run summary" })).toBeVisible();
    expect(screen.queryByText(/Where the time went/i)).toBeNull();
  });

  it("shows the phase breakdown on the Log tab, collapsed behind its headline", async () => {
    getRun.mockResolvedValue(run([]));

    renderDetail("?tab=log");

    // The number says what it measures — the tail — rather than competing with the run's own
    // Duration tile for "the" total. 03:30:00 to 03:32:00 is two minutes.
    const headline = await screen.findByText(/after the last person finished/i);
    // Scoped to the card: the log panel below renders the same stage labels for its own lines, so an
    // unscoped query matches those and proves nothing about this card.
    const card = headline.closest("div[class*='rounded']") as HTMLElement;
    // users_done 03:30:00 -> finished 03:32:00. The number is the whole point of the collapsed state,
    // so assert the value, not just that some text is present.
    expect(within(card).getByText("2m 0s")).toBeInTheDocument();
    expect(within(card).queryByText(/ordering rows/i)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /time went/i }));
    expect(within(card).getByText(/ordering rows/i)).toBeInTheDocument();
    // A phase over a minute reads like the total above it: ordering ran 03:30:30 -> 03:32:00.
    expect(within(card).getByText("1m 30s")).toBeInTheDocument();
  });

  it("never shows a marker as a phase — 'all people done' has no duration", async () => {
    // It is a MOMENT, not work: its "duration" is the gap to the next stage, which is ~0 by
    // definition, so it rendered an empty bar labelled "0s" that looked like a bug.
    getRun.mockResolvedValue(run([]));

    renderDetail("?tab=log");

    const headline = await screen.findByText(/after the last person finished/i);
    const card = headline.closest("div[class*='rounded']") as HTMLElement;
    await userEvent.click(screen.getByRole("button", { name: /time went/i }));

    expect(within(card).queryByText(/all people done/i)).toBeNull();
    expect(within(card).queryByText(/run finished/i)).toBeNull();
  });
});

describe("RunDetail — SSE stage events only refetch THIS run", () => {
  /** Emit a stage event and let whatever refetch it queues start. */
  let seq = 0;
  async function stage(user: string, name: string, runId = 2) {
    seq += 1;
    await act(async () => {
      FakeEventSource.instances.at(-1)?.emit("run.user.stage", { seq, user, stage: name, counts: {}, run_id: runId });
    });
  }

  it("does not refetch when the stage event belongs to a different run", async () => {
    // Sitting on finished run #2 while another run (#40) streams its own stage events used to
    // refetch #2 on every one of them.
    getRun.mockResolvedValue(run([]));
    renderDetail();
    await openTab();
    const reads = getRun.mock.calls.length;

    await stage("someoneelse", "done", 999);

    expect(getRun.mock.calls.length).toBe(reads);
  });

  it.each(["done", "error", "skipped", "cold_start"])(
    "reads the run again on someone's last stage (%s), and only logs the ones before it",
    async (last) => {
      getRun.mockResolvedValue(liveRun(["sarah", "mike"]));
      renderDetail("?tab=log");
      await screen.findByRole("log", { name: /Run activity log/i });
      const reads = getRun.mock.calls.length;

      await stage("sarah", "curating");
      expect(within(screen.getByRole("log")).getByText(/choosing titles/)).toBeInTheDocument();
      expect(getRun.mock.calls.length).toBe(reads);

      await stage("sarah", last);
      await waitFor(() => expect(getRun.mock.calls.length).toBeGreaterThan(reads));
    },
  );

  it("reads a queued run again on any stage, since it has just started", async () => {
    getRun.mockResolvedValue(liveRun([], { status: "queued", began_at: null }));
    renderDetail();
    await openTab();
    const reads = getRun.mock.calls.length;

    await stage("Shortlist", "preparing");

    await waitFor(() => expect(getRun.mock.calls.length).toBeGreaterThan(reads));
  });

  it("re-reads the run and its log when the stream comes back", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();
    await openTab();
    FakeEventSource.instances.at(-1)?.emit("hello", {});
    const runReads = getRun.mock.calls.length;
    const logReads = getRunLog.mock.calls.length;

    FakeEventSource.instances.at(-1)?.emit("hello", {});

    await waitFor(() => expect(getRun.mock.calls.length).toBeGreaterThan(runReads));
    expect(getRunLog.mock.calls.length).toBeGreaterThan(logReads);
  });

  it("re-reads the activity log when this run finishes", async () => {
    // The warnings and errors a run logs reach its log through the log endpoint only — the SSE stage
    // stream carries narration. Without a re-read, someone who watched the run live never saw one.
    getRun.mockResolvedValue(run([]));
    renderDetail();
    await openTab();

    const logReads = getRunLog.mock.calls.length;
    FakeEventSource.instances.at(-1)?.emit("run.finished", { run_id: 2, status: "ok" });

    await waitFor(() =>
      expect(getRunLog.mock.calls.length).toBeGreaterThan(logReads),
    );
  });
});

describe("RunDetailPage — a queued run has not started", () => {
  it("says it is waiting, not that it started and is still running", async () => {
    // `runs.started_at` is the INSERT default — stamped when the run was ASKED for. The header read
    // "started <time> · still running" directly under a badge saying "Queued", and because the Rows
    // page's Run button navigates straight here, that contradiction was the first thing you saw
    // after pressing it.
    getRun.mockResolvedValue({
      ...run([]),
      status: "queued",
      started_at: "2026-07-15T04:18:00Z",
      // NULL, because status and `began_at` are written in the same commit — a queued run has never
      // had one. Set, this fixture described a state the code cannot produce, and the assertion
      // below would have passed with the queued branch deleted.
      began_at: null,
      finished_at: null,
      users: [],
      stats: {},
    });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(within(header).getByText(/waiting to start/i)).toBeInTheDocument();
    expect(screen.queryByText(/still running/i)).toBeNull();
  });

  it("says a run cancelled while queued never started, not when it finished", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "aborted", began_at: null, users: [], stats: {} });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(header.textContent).toMatch(/never started/);
    expect(header.textContent).not.toMatch(/finished|still running/);
  });

  it("says a run doesn't exist when the address holds no run number", async () => {
    renderWithProviders(<RunDetailPage />, { at: "/runs/abc", path: "/runs/:id" });

    expect(await screen.findByText("That run doesn’t exist")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to all runs" })).toHaveAttribute("href", "/runs");
    expect(getRun).not.toHaveBeenCalled();
  });

});

describe("RunDetailPage — a run that failed for PEOPLE, not for itself", () => {
  beforeEach(() => {
    listCollections.mockResolvedValue([]);
  });

  const PLEX_409 =
    "BadRequest: (409) conflict; http://plex:32400/library/sections/2/all?id=578636 <html><head><title>Conflict</title></head></html>";

  /** Run 4 on a real 46-user server: `users_ok: 45, users_error: 1`, `stats.error` null, no
   *  promotion blockers. The page said the run failed and then rendered no banner at all. */
  function runWithFailures(
    failures: { name: string; error: string }[],
    ok = 45,
  ): RunDetail {
    const base = run([]);
    return {
      ...base,
      status: "error",
      error: null,
      promotion_blockers: [],
      privacy: null,
      stats: {
        users_ok: ok,
        users_error: failures.length,
        titles_requested: 0,
      },
      users: [
        ...base.users,
        ...failures.map((f) => ({
          ...base.users[0]!,
          username: f.name,
          slug: f.name.toLowerCase(),
          display_name: f.name,
          status: "error",
          error: f.error,
        })),
      ],
    } as RunDetail;
  }

  it("names the person and the reason instead of an empty failure", async () => {
    getRun.mockResolvedValue(
      runWithFailures([{ name: "Jarrah", error: PLEX_409 }]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/1 person didn.t get their rows/i);
    expect(alert).toHaveTextContent(/Jarrah/);
    expect(alert).toHaveTextContent(/409/);
  });

  it("groups people under one shared cause rather than repeating it per person", async () => {
    // A PMS outage fails everyone with the same CLASS of error, but never the same string: the
    // engine stores `f"{type(e).__name__}: {e}"` and a plexapi message embeds that user's own
    // ratingKey and row title. Grouping on the raw text therefore reported one 500 as "4 people
    // didn't get their rows, for 4 different reasons" — the exact opposite of what this banner is
    // for. These three differ byte-for-byte, exactly as they would on a real server.
    getRun.mockResolvedValue(
      runWithFailures([
        {
          name: "Jarrah",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/2/all?id=771",
        },
        {
          name: "Sam",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/2/all?id=982",
        },
        {
          name: "Nikki",
          error:
            "BadRequest: (500) internal_server_error; http://pms:32400/library/sections/1/all?id=1043",
        },
      ]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/3 people didn.t get their rows/i);
    expect(alert).not.toHaveTextContent(/different reasons/i);
    expect(alert).toHaveTextContent(/Jarrah, Sam, Nikki/);
    expect(within(alert).getAllByText(/internal_server_error/i)).toHaveLength(
      1,
    );
    // The plain sentence sits with the raw text, and nothing above the tabs reports the outage again.
    expect(alert).toHaveTextContent(/returned a 500 error/);
    await screen.findAllByText(/Guest/);
    expect(screen.queryByText(/failed with the same problem/i)).toBeNull();
  });

  it("says so when the failures had different causes", async () => {
    getRun.mockResolvedValue(
      runWithFailures([
        { name: "Jarrah", error: PLEX_409 },
        { name: "Sam", error: "ConnectionError: No route to host" },
      ]),
    );
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(
      /2 people didn.t get their rows, for 2 different reasons/i,
    );
  });

  it("still leads with the run-level reason when there is one", async () => {
    // A run-level failure is not a per-person one, and must not be reworded as though it were.
    const base = runWithFailures([{ name: "Jarrah", error: PLEX_409 }]);
    getRun.mockResolvedValue({
      ...base,
      error: "Engine blew up before it started",
    });
    renderDetail();

    const alert = await screen.findByTestId("run-failure");
    expect(alert).toHaveTextContent(/didn.t finish cleanly/i);
    expect(alert).toHaveTextContent(/Engine blew up before it started/);
  });

  it.each(["people", "rows", "log"])(
    "says a shared cause above the tabs on the %s tab when the banner shows a run-level reason",
    async (tab) => {
      const base = runWithFailures([
        { name: "Jarrah", error: "HTTP 500 while updating collection 12" },
        { name: "Sam", error: "HTTP 500 while updating collection 99" },
      ]);
      getRun.mockResolvedValue({ ...base, error: "Engine blew up before it started" });
      renderDetail(`?tab=${tab}`);

      const line = await screen.findByText("2 people failed with the same problem.");
      const tabs = screen.getByRole("tablist", { name: "Run detail sections" });
      expect(line.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    },
  );

  it("names people, not their internal slugs, on the Log tab", async () => {
    getRun.mockResolvedValue(runWithFailures([{ name: "Jarrah", error: PLEX_409 }]));
    getRunLog.mockResolvedValue([
      { seq: 0, run_id: 2, ts: "2026-07-15T04:18:05Z", user: "jarrah", stage: "curating", counts: {} },
    ]);
    renderDetail("?tab=log");

    const filter = await screen.findByRole("combobox");
    expect(within(filter).getByRole("option", { name: "Jarrah" })).toHaveValue("jarrah");
    expect(within(filter).queryByRole("option", { name: "jarrah" })).toBeNull();
  });

  it("shows no banner on a healthy run", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    await screen.findAllByText(/Guest/);
    expect(screen.queryByTestId("run-failure")).toBeNull();
  });
});

describe("RunDetailPage — header actions", () => {
  beforeEach(() => {
    listCollections.mockResolvedValue([]);
    startRun.mockResolvedValue({ run_id: 42 });
  });

  it("offers the log as a download, the same file the Log tab gives", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    const download = within(header).getByRole("link", { name: /Download log/ });
    expect(download.getAttribute("href")).toMatch(/\/api\/runs\/2\/log\?format=text$/);
    expect(download).toHaveAttribute("download");
  });

  const asked = (requested: { user_ids: number[] | null; collection_ids: number[] | null; dry_run: boolean }) => ({
    ...run([]),
    stats: { users_ok: 1, users_error: 0, requested },
  });

  it.each([
    ["Run again", { user_ids: null, collection_ids: null, dry_run: false }],
    ["Run again", { user_ids: [5], collection_ids: [7], dry_run: false }],
    ["Run again (dry run)", { user_ids: null, collection_ids: [7], dry_run: true }],
  ])("%s sends back exactly what the run was asked for: %o", async (label, requested) => {
    getUsers.mockResolvedValue([{ id: 5, slug: "sarah", username: "sarah", display_name: "sarah" }]);
    listCollections.mockResolvedValue([{ id: 7, slug: "gems", name: "Hidden Gems" }]);
    getRun.mockResolvedValue(asked(requested));
    renderDetail();

    const button = await screen.findByRole("button", { name: label });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);

    expect(startRun).toHaveBeenCalledWith(requested);
  });

  it("offers every row instead, and says why, when a row the run covered has been deleted", async () => {
    getRun.mockResolvedValue(asked({ user_ids: null, collection_ids: [7], dry_run: false }));
    renderDetail();

    expect(await screen.findByText(/no longer exists, so it can.t be run again/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run all rows now" }));

    expect(startRun).toHaveBeenCalledWith({});
  });

  it("starts a run of everything, labelled as that, and opens it", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    await userEvent.click(within(header).getByRole("button", { name: "Run all rows now" }));

    expect(startRun).toHaveBeenCalledWith({});
    await waitFor(() => expect(getRun).toHaveBeenCalledWith(42));
  });

  it("dates a finished run by when it finished", async () => {
    getRun.mockResolvedValue(run([]));
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(header.textContent).toMatch(/finished /);
    expect(header.textContent).not.toMatch(/started |still running/);
    // No dot chain, and the relative time is glued to its date so it never wraps alone on a phone.
    expect(header.textContent).not.toContain("·");
    expect(header.textContent).toMatch(/finished .+ \(.+ago\)/);
    expect(within(header).getByText(/^\(.+ago\)$/)).toHaveClass("whitespace-nowrap");
    // The Result cell says how it went.
    expect(within(header).queryByText("OK")).toBeNull();
  });

  it("dates a running run by when it started", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(header.textContent).toMatch(/started /);
    // The live card says it is running.
    expect(header.textContent).not.toMatch(/finished |waiting to start|running|ago/i);
  });

  it("stops this run and holds the button at Stopping…", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    cancelRun.mockResolvedValue({});
    renderDetail();

    await userEvent.click(await screen.findByRole("button", { name: "Stop run" }));

    expect(cancelRun).toHaveBeenCalledWith(2);
    expect(await screen.findByRole("button", { name: /Stopping…/ })).toBeDisabled();
  });

  it("still says Stopping… after a refresh, because the run records that it was asked to stop", async () => {
    const running = run([]);
    getRun.mockResolvedValue({
      ...running,
      status: "running",
      finished_at: null,
      stats: { ...running.stats, cancel_requested: true },
    });
    renderDetail();

    expect(await screen.findByRole("button", { name: /Stopping…/ })).toBeDisabled();
  });

  it("says why a Stop was refused, and reads the run again", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    cancelRun.mockRejectedValue(new ApiError(409, "This run isn't currently running."));
    renderDetail();
    const stop = await screen.findByRole("button", { name: "Stop run" });
    const reads = getRun.mock.calls.length;

    await userEvent.click(stop);

    expect(await screen.findByText(/this run isn't currently running/i)).toBeInTheDocument();
    await waitFor(() => expect(getRun.mock.calls.length).toBeGreaterThan(reads));
  });

  it("offers no second run while this one is still going", async () => {
    getRun.mockResolvedValue({ ...run([]), status: "running", finished_at: null });
    renderDetail();

    const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
    expect(within(header).queryByRole("button", { name: "Run all rows now" })).toBeNull();
    expect(within(header).getByRole("button", { name: /Stop run/ })).toBeInTheDocument();
  });
});

describe("RunDetailPage — a run started from the page starts the new run's page from nothing", () => {
  const line = (run_id: number, seq: number, user: string) => ({
    seq,
    run_id,
    ts: "2026-07-15T04:18:05Z",
    user,
    stage: "curating",
    counts: {},
  });

  beforeEach(() => {
    startRun.mockResolvedValue({ run_id: 42 });
    cancelRun.mockResolvedValue({});
    getRunLog.mockImplementation(async (id: number) =>
      id === 2 ? [line(2, 0, "oldperson"), line(2, 1, "oldperson")] : [line(42, 0, "newperson")],
    );
  });

  it("drops the old run's log and its Stop state", async () => {
    let oldFinished = false;
    getRun.mockImplementation(async (id: number) =>
      id === 2
        ? { ...run([]), finished_at: oldFinished ? "2026-07-15T04:24:00Z" : null, status: oldFinished ? "cancelled" : "running" }
        : { ...run([]), id, finished_at: null, status: "running" },
    );
    cancelRun.mockImplementation(async () => {
      oldFinished = true;
      return {};
    });
    renderDetail();

    await userEvent.click(await screen.findByRole("button", { name: "Stop run" }));
    await userEvent.click(await screen.findByRole("button", { name: "Run all rows now" }));

    expect(await screen.findByRole("button", { name: "Stop run" })).toBeEnabled();
    await userEvent.click(screen.getByRole("tab", { name: /Log/ }));
    expect((await screen.findAllByText(/newperson/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/oldperson/)).not.toBeInTheDocument();
  });
});
