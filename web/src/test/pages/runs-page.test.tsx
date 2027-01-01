import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { RunsPage } from "@/pages/runs";
import { FakeEventSource } from "@/test/support/fake-event-source";

const { getRuns, clearRuns, startRun, cancelRun, listCollections, getJobs, getRunsSummary, getSchedule, getNotifications, dismissNotification } = vi.hoisted(() => ({
  getNotifications: vi.fn(async (): Promise<{ notifications: unknown[]; dismissed: string[] }> => ({ notifications: [], dismissed: [] })),
  dismissNotification: vi.fn(async (_id: string) => undefined),
  getRuns: vi.fn(),
  clearRuns: vi.fn(),
  cancelRun: vi.fn(),
  listCollections: vi.fn(async (): Promise<unknown[]> => []),
  getSchedule: vi.fn(async () => ({ rows: [], jobs: [] })),
  startRun: vi.fn(),
  // The page also renders the background-jobs history; unmocked it would error and put a second
  // alert on screen, which is not what these tests are about.
  getJobs: vi.fn(async () => []),
  getRunsSummary: vi.fn(
    async (): Promise<{
      total: number;
      ok: number;
      error: number;
      last_finished: string | null;
      last_status: string | null;
      warned: number;
      newest_warned: { id: number; privacy: unknown } | null;
      unresolved: unknown;
    }> => ({
      total: 0,
      ok: 0,
      error: 0,
      last_finished: null,
      last_status: null,
      warned: 0,
      newest_warned: null,
      unresolved: null,
    }),
  ),
}));

// Only the transport is faked — ApiError and apiErrorMessage stay real, because the whole point is
// that the server's own words reach the screen.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getRuns: (...args: unknown[]) => getRuns(...args),
      clearRuns: () => clearRuns(),
      startRun: (body: unknown) => startRun(body),
      getJobs: () => getJobs(),
      getRunsSummary: () => getRunsSummary(),
      getSchedule: () => getSchedule(),
      getNotifications: () => getNotifications(),
      dismissNotification: (id: string) => dismissNotification(id),
      cancelRun: (id: number) => cancelRun(id),
      listCollections: () => listCollections(),
    },
  };
});

vi.stubGlobal("EventSource", FakeEventSource);

const START_FAILURE =
  "Service temporarily unavailable — try again in a moment.";

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <p data-testid="path">{location.pathname}</p>
      <button onClick={() => void navigate(-1)}>back</button>
    </>
  );
}

function renderPage(url = "/runs") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <RunsPage />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RunsPage", () => {
  beforeEach(() => {
    getRuns.mockReset();
    startRun.mockReset();
    getRunsSummary.mockReset();
    getSchedule.mockReset();
  });

  it("clears a finished run from the list without a manual refresh", async () => {
    // The list had no live updates at all: no SSE, no polling. A run that finished left its row
    // reading "Running" with a ticking timer for as long as the page stayed open — so a cancel that
    // HAD worked looked like one that was ignored, which is exactly how it was reported (a large production server,
    // 2026-08-13: the log said the run completed at 2m51s while this page still said Running at
    // 3m20s).
    const running = {
      id: 2,
      trigger: "manual",
      status: "running",
      started_at: "2026-07-15T04:18:00Z",
      finished_at: null,
      dry_run: false,
      stats: {},
    };
    getRuns.mockResolvedValue([running]);
    renderPage();
    expect(await screen.findByText(/Running/i)).toBeTruthy();

    getRuns.mockResolvedValue([
      { ...running, status: "aborted", finished_at: "2026-07-15T04:21:00Z" },
    ]);
    FakeEventSource.instances.at(-1)?.emit("run.finished", {
      run_id: 2,
      status: "aborted",
    });

    await waitFor(() => expect(screen.getByText("Stopped")).toBeTruthy());
    expect(screen.queryByText(/^Running$/)).toBeNull();
  });

  // A scheduled run starts while the page lists only finished ones, so nothing is polling.
  it.each([
    ["says a run has started", "run.progress", { run_id: 3, status: "running" }],
    ["comes back after being lost", "hello", {}],
  ])("lists a new run when the stream %s", async (_case, name, data) => {
    getRuns.mockResolvedValue([]);
    renderPage();
    await screen.findByText(/No run history/i);
    FakeEventSource.instances.at(-1)?.emit("hello", {});

    getRuns.mockResolvedValue([
      {
        id: 3, trigger: "schedule", status: "running", started_at: "2026-07-15T04:18:00Z",
        finished_at: null, dry_run: false, stats: {},
      },
    ]);
    FakeEventSource.instances.at(-1)?.emit(name, data);

    expect(await screen.findByText(/^Running$/)).toBeTruthy();
  });

  it("counts skipped people in neutral text, and says when the next run is", async () => {
    // A skipped person is not a problem, so a healthy no-op run must not read like a warning; and
    // "Next run" answers with a time until, not the "just now" of a time ago clamped at zero.
    getRuns.mockResolvedValue([
      {
        id: 7,
        trigger: "schedule",
        status: "ok",
        started_at: "2026-07-15T04:18:00Z",
        began_at: "2026-07-15T04:18:00Z",
        finished_at: "2026-07-15T04:19:00Z",
        dry_run: false,
        stats: { users_ok: 0, users_skipped: 46, users_error: 0 },
      },
    ]);
    getRunsSummary.mockResolvedValue({ total: 1, ok: 1, error: 0, last_finished: "2026-07-15T04:19:00Z", last_status: "ok", warned: 0, newest_warned: null, unresolved: null });
    getSchedule.mockResolvedValue({
      rows: [{ cron: "30 2 * * *", next_run: new Date(Date.now() + 12.5 * 3600_000).toISOString() }],
      jobs: [],
    } as never);
    renderPage();
    const people = await screen.findByText(/0 of 46/);
    expect(people.className).not.toContain("text-warning");
    expect(await screen.findByText(/^Next run .* at /)).toBeInTheDocument();
  });

  it("surfaces the server's reason when a run can't start", async () => {
    getRuns.mockResolvedValue([]);
    startRun.mockRejectedValue(new ApiError(503, START_FAILURE));
    renderPage();
    await screen.findByText(/No run history/i);

    await userEvent.click(
      screen.getByRole("button", { name: /Run all rows now/i }),
    );

    // The failure used to be swallowed: the button just stopped, as if nothing had happened.
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Service temporarily unavailable/i,
    );
  });

  it("offers the run that is already going instead of a second one", async () => {
    getRuns.mockResolvedValue([
      {
        id: 5,
        trigger: "manual",
        status: "queued",
        started_at: "2026-07-15T04:18:00Z",
        finished_at: null,
        dry_run: false,
        stats: { requested: { user_ids: null, collection_ids: null, dry_run: false } },
      },
    ]);
    renderPage();

    expect(await screen.findByRole("link", { name: "See the run" })).toHaveAttribute("href", "/runs/5");
    expect(screen.queryByRole("button", { name: /Run all rows now/i })).toBeNull();
  });

  it("says nothing when the run starts", async () => {
    getRuns.mockResolvedValue([]);
    startRun.mockResolvedValue({ run_id: 1 });
    renderPage();
    await screen.findByText(/No run history/i);

    await userEvent.click(
      screen.getByRole("button", { name: /Run all rows now/i }),
    );

    expect(startRun).toHaveBeenCalledWith({});
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("RunsPage — the headline above the table", () => {
  beforeEach(() => {
    getRuns.mockReset();
    getRuns.mockResolvedValue([]);
    startRun.mockReset();
    getRunsSummary.mockReset();
    getSchedule.mockReset();
  });

  const summaryOf = (over: object) => ({
    total: 1,
    ok: 1,
    error: 0,
    last_finished: "2026-09-04T18:00:00Z",
    last_status: "ok",
    warned: 0,
    newest_warned: null,
    unresolved: null,
    ...over,
  });
  const flagged = { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [] };
  const run = (over: object) => ({
    id: 7,
    trigger: "schedule",
    status: "ok",
    started_at: "2026-09-04T17:58:00Z",
    finished_at: "2026-09-04T18:00:00Z",
    dry_run: false,
    stats: { users_ok: 3, users_error: 0 },
    ...over,
  });

  it("says nothing above a healthy history, and no result word on a clean run", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({}));
    getRuns.mockResolvedValue([run({})]);
    renderPage();

    expect(await screen.findByRole("link", { name: "#7" })).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByText("OK")).toBeNull();
  });

  it("marks a run with a privacy warning, on its line and above the table", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({ warned: 1, newest_warned: { id: 7, privacy: flagged } }));
    getRuns.mockResolvedValue([run({ privacy: flagged })]);
    renderPage();

    expect(await screen.findByText("1 warning")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 run has warnings.");
  });

  it("links the newest warned run even when it is older than the page has loaded", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({ total: 60, ok: 60, warned: 2, newest_warned: { id: 3, privacy: flagged } }));
    renderPage();

    expect(await screen.findByRole("link", { name: "Open run #3" })).toHaveAttribute("href", "/runs/3");
  });

  const unresolved = { id: 5, started_at: "2026-08-07T02:00:00", failed: "", alert_id: "run-failed-5" };

  it("names the failed run nothing has made good, until it is dismissed", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({ error: 3, unresolved }));
    getNotifications.mockResolvedValueOnce({ notifications: [], dismissed: [] });
    getNotifications.mockResolvedValueOnce({ notifications: [], dismissed: ["run-failed-5"] });
    renderPage();

    expect(await screen.findByRole("link", { name: "Open run #5" })).toHaveAttribute("href", "/runs/5");
    expect(screen.getByRole("status")).toHaveTextContent(/^The run on .+ at .+ failed\./);

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(dismissNotification).toHaveBeenCalledWith("run-failed-5");
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  });

  it("says who failed when the rest of the run finished", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({ unresolved: { ...unresolved, failed: "2 people failed" } }));
    renderPage();

    expect(await screen.findByText(/^2 people failed in the run on /)).toBeInTheDocument();
  });

  it("still shows a failed run when the dismissals cannot be read", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({ unresolved }));
    getNotifications.mockRejectedValueOnce(new ApiError(500, "boom"));
    renderPage();

    expect(await screen.findByRole("link", { name: "Open run #5" })).toBeInTheDocument();
  });

  it("says nothing about failures a later run made good", async () => {
    // The warning proves the summary was read, so the missing failure is not just a page still loading.
    getRunsSummary.mockResolvedValue(
      summaryOf({ total: 12, ok: 9, error: 3, warned: 1, newest_warned: { id: 7, privacy: flagged } }),
    );
    renderPage();

    const line = await screen.findByRole("status");
    await waitFor(() => expect(getNotifications).toHaveResolved());
    expect(line).toHaveTextContent("1 run has warnings.");
    expect(line).not.toHaveTextContent("failed");
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });

  it("says so when the history's warnings cannot be read", async () => {
    getRunsSummary.mockRejectedValue(new ApiError(500, "boom"));
    renderPage();

    expect(await screen.findByRole("button", { name: /try again/i })).toBeInTheDocument();
  });

  it("names failures and a dry run on the run's own line", async () => {
    getRunsSummary.mockResolvedValue(summaryOf({}));
    getRuns.mockResolvedValue([run({ status: "error", dry_run: true, stats: { users_ok: 2, users_error: 1, shared_error: 1 } })]);
    renderPage();

    expect(await screen.findByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("Dry run")).toBeInTheDocument();
    expect(screen.getByText("1 failed")).toBeInTheDocument();
    expect(screen.getByText("1 shared row failed")).toBeInTheDocument();
  });

  it("labels the added / removed figures the way the run's own page does", async () => {
    // Run detail calls these "added" and "removed"; the column heads and the phone line must too.
    getRunsSummary.mockResolvedValue({
      total: 1,
      ok: 1,
      error: 0,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "ok",
      warned: 0,
      newest_warned: null,
      unresolved: null,
    });
    getRuns.mockResolvedValue([
      {
        id: 7,
        trigger: "schedule",
        status: "ok",
        started_at: "2026-09-04T17:58:00Z",
        finished_at: "2026-09-04T18:00:00Z",
        dry_run: false,
        stats: {
          users_ok: 3,
          users_error: 0,
          titles_added: 60,
          titles_removed: 4,
        },
      },
    ]);
    renderPage();

    expect(await screen.findByText(/60/)).toBeInTheDocument();
    expect(screen.getByText(/added/)).toBeInTheDocument();
    expect(screen.getByText(/removed/)).toBeInTheDocument();
  });

  it("says nothing about titles removed when none were", async () => {
    // "−0" is not a fact anyone needs; it was only ever there to complete the "+N/−N" shape.
    getRunsSummary.mockResolvedValue({
      total: 1,
      ok: 1,
      error: 0,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "ok",
      warned: 0,
      newest_warned: null,
      unresolved: null,
    });
    getRuns.mockResolvedValue([
      {
        id: 7,
        trigger: "schedule",
        status: "ok",
        started_at: "2026-09-04T17:58:00Z",
        finished_at: "2026-09-04T18:00:00Z",
        dry_run: false,
        stats: {
          users_ok: 3,
          users_error: 0,
          titles_added: 60,
          titles_removed: 0,
        },
      },
    ]);
    renderPage();

    expect(await screen.findByText(/added/)).toBeInTheDocument();
    expect(screen.queryByText(/removed/)).toBeNull();
  });
});

const RUNNING = {
  id: 4,
  trigger: "manual",
  status: "running",
  started_at: "2026-07-15T04:18:00Z",
  began_at: "2026-07-15T04:18:00Z",
  finished_at: null,
  dry_run: false,
  stats: { users_ok: 0, users_error: 0 },
};

describe("RunsPage — a run's row", () => {
  beforeEach(() => {
    getRuns.mockReset();
    getRuns.mockResolvedValue([RUNNING]);
    cancelRun.mockReset();
    getRunsSummary.mockReset();
    getRunsSummary.mockResolvedValue({ total: 1, ok: 0, error: 0, last_finished: null, last_status: null, warned: 0, newest_warned: null, unresolved: null });
  });

  it("navigates once when the run number is clicked", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("link", { name: "#4" }));
    expect(screen.getByTestId("path")).toHaveTextContent("/runs/4");

    await userEvent.click(screen.getByRole("button", { name: "back" }));

    expect(screen.getByTestId("path")).toHaveTextContent(/^\/runs$/);
  });

  it("stays put on a Ctrl-click, which opens the run in a new tab", async () => {
    renderPage();
    const user = userEvent.setup();
    const link = await screen.findByRole("link", { name: "#4" });

    await user.keyboard("{Control>}");
    await user.click(link);
    await user.keyboard("{/Control}");

    expect(screen.getByTestId("path")).toHaveTextContent(/^\/runs$/);
  });

  it("still says Stopping for a run asked to stop before the page was loaded", async () => {
    getRuns.mockResolvedValue([{ ...RUNNING, stats: { ...RUNNING.stats, cancel_requested: true } }]);
    renderPage();

    expect(await screen.findByRole("button", { name: /stopping/i })).toBeDisabled();
  });

  it("says why a Stop was refused, and reads the runs again", async () => {
    cancelRun.mockRejectedValue(new ApiError(409, "This run isn't currently running."));
    renderPage();
    const stop = await screen.findByRole("button", { name: /stop run/i });
    const reads = getRuns.mock.calls.length;

    await userEvent.click(stop);

    expect(await screen.findByRole("alert")).toHaveTextContent("This run isn't currently running.");
    await waitFor(() => expect(getRuns.mock.calls.length).toBeGreaterThan(reads));
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/runs$/);
  });

  it("names the filtered row without its template braces", async () => {
    listCollections.mockResolvedValueOnce([{ slug: "picked", name: "{library_name} Picked for You" }]);
    renderPage("/runs?row=picked");

    const badge = (await screen.findByText("Showing runs that built")).parentElement!;
    await waitFor(() => expect(badge).toHaveTextContent("Picked for You"));
    expect(badge.textContent).not.toMatch(/[{}]/);
  });
});

function finishedRun(id: number) {
  return { ...RUNNING, id, status: "ok", finished_at: "2026-07-15T04:19:00Z" };
}

describe("RunsPage — history, paging and the row filter", () => {
  beforeEach(() => {
    getRuns.mockReset();
    getRuns.mockResolvedValue([finishedRun(60)]);
    clearRuns.mockReset();
    getRunsSummary.mockReset();
    getRunsSummary.mockResolvedValue({ total: 1, ok: 1, error: 0, last_finished: null, last_status: null, warned: 0, newest_warned: null, unresolved: null });
    getSchedule.mockReset();
  });

  async function openClearDialog() {
    await userEvent.click(await screen.findByRole("button", { name: "More run actions" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Clear run history" }));
    return screen.findByRole("dialog");
  }
  const confirmIn = (dialog: HTMLElement) =>
    userEvent.click(within(dialog).getByRole("button", { name: "Clear run history" }));

  it("asks before clearing, and clears only once confirmed", async () => {
    clearRuns.mockResolvedValue({ deleted: 1 });
    renderPage();

    const dialog = await openClearDialog();
    expect(clearRuns).not.toHaveBeenCalled();
    await confirmIn(dialog);

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(clearRuns).toHaveBeenCalledTimes(1);
  });

  it("keeps the dialog open and says why when the clear is refused", async () => {
    clearRuns.mockRejectedValue(new ApiError(409, "A run is in progress."));
    renderPage();

    const dialog = await openClearDialog();
    await confirmIn(dialog);

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("A run is in progress.");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("loads the next page after the oldest run on screen", async () => {
    getRuns
      .mockResolvedValueOnce(Array.from({ length: 50 }, (_, i) => finishedRun(100 - i)))
      .mockResolvedValue([finishedRun(1)]);
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Load 50 more" }));

    expect(getRuns).toHaveBeenNthCalledWith(1, undefined, undefined, 50);
    await waitFor(() => expect(getRuns).toHaveBeenLastCalledWith(undefined, 51, 50));
  });

  it("asks for one row's runs when filtered, and offers no clear", async () => {
    renderPage("/runs?row=picked");

    expect(await screen.findByRole("link", { name: "#60" })).toBeInTheDocument();
    expect(getRuns).toHaveBeenCalledWith("picked", undefined, 50);
    expect(screen.queryByRole("button", { name: "More run actions" })).toBeNull();
  });
});
