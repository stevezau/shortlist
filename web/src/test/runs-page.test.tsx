import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { RunsPage } from "@/pages/runs";

const { getRuns, startRun, cancelRun, listCollections, getJobs, getRunsSummary, getSchedule } = vi.hoisted(() => ({
  getRuns: vi.fn(),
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
    }> => ({
      total: 0,
      ok: 0,
      error: 0,
      last_finished: null,
      last_status: null,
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
      getRuns: () => getRuns(),
      startRun: (body: unknown) => startRun(body),
      getJobs: () => getJobs(),
      getRunsSummary: () => getRunsSummary(),
      getSchedule: () => getSchedule(),
      cancelRun: (id: number) => cancelRun(id),
      listCollections: () => listCollections(),
    },
  };
});

/** An EventSource whose listeners a test can fire, so a live `run.finished` can be simulated. */
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  listeners: Record<string, ((event: MessageEvent<string>) => void)[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeEventSource.instances.push(this);
  }
  addEventListener(
    type: string,
    handler: (event: MessageEvent<string>) => void,
  ) {
    (this.listeners[type] ??= []).push(handler);
  }
  removeEventListener() {}
  close() {}
  emit(type: string, data: unknown) {
    for (const handler of this.listeners[type] ?? []) {
      handler({ data: JSON.stringify(data) } as MessageEvent<string>);
    }
  }
}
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

    await waitFor(() => expect(screen.getByText(/aborted/i)).toBeTruthy());
    expect(screen.queryByText(/^Running$/)).toBeNull();
  });

  it("counts skipped people in neutral text, and says how long until the next run", async () => {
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
    getRunsSummary.mockResolvedValue({ total: 1, ok: 1, error: 0, last_finished: "2026-07-15T04:19:00Z", last_status: "ok" });
    getSchedule.mockResolvedValue({
      rows: [{ cron: "30 2 * * *", next_run: new Date(Date.now() + 12.5 * 3600_000).toISOString() }],
      jobs: [],
    } as never);
    renderPage();
    const skipped = await screen.findByText(/46 skipped/);
    expect(skipped.className).not.toContain("text-warning");
    expect(await screen.findByText(/^in 12h/)).toBeInTheDocument();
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
  });

  // Four tiles — Runs 1 / Succeeded 1 / Failed 0 / Last run — gave four boxes to one run's worth of
  // information, three of them derivable from the fourth (audit finding, Sep 2026). Two tiles now:
  // when it last ran, and how the history reads.
  it("does not spend a tile each on numbers derivable from the count", async () => {
    getRunsSummary.mockResolvedValue({
      total: 1,
      ok: 1,
      error: 0,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "ok",
    });
    renderPage();

    expect(await screen.findByText("Last run")).toBeInTheDocument();
    expect(screen.getByText("Runs recorded")).toBeInTheDocument();
    expect(screen.getByText(/all finished cleanly/i)).toBeInTheDocument();
    expect(screen.queryByText("Succeeded")).toBeNull();
    expect(screen.queryByText("Failed")).toBeNull();
  });

  it("does not call a run with a privacy warning clean", async () => {
    // The strip said "all finished cleanly" for a run the dashboard and the run page call
    // "OK with warnings".
    getRunsSummary.mockResolvedValue({
      total: 1,
      ok: 1,
      error: 0,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "ok",
    });
    getRuns.mockResolvedValue([
      {
        id: 7,
        trigger: "schedule",
        status: "ok",
        started_at: "2026-09-04T17:58:00Z",
        finished_at: "2026-09-04T18:00:00Z",
        dry_run: false,
        privacy: { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [] },
        stats: { users_ok: 3, users_error: 0 },
      },
    ]);
    renderPage();

    expect(await screen.findByText("1 with warnings")).toBeInTheDocument();
    expect(screen.queryByText(/all finished cleanly/i)).toBeNull();
    expect(screen.getAllByText(/^OK · \d+ warnings?$/).length).toBeGreaterThan(0);
  });

  it("keeps the one number that cannot be derived — how many failed", async () => {
    getRunsSummary.mockResolvedValue({
      total: 12,
      ok: 9,
      error: 3,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "error",
    });
    renderPage();

    expect(await screen.findByText("Runs recorded")).toBeInTheDocument();
    expect(screen.getByText("3 failed")).toBeInTheDocument();
  });

  it("labels the added / removed figures the way the run's own page does", async () => {
    // "3 ok · +60/−0" in the Users column had no legend, while run detail calls the same two
    // figures "added" and "removed" — one fact, two vocabularies.
    getRunsSummary.mockResolvedValue({
      total: 1,
      ok: 1,
      error: 0,
      last_finished: "2026-09-04T18:00:00Z",
      last_status: "ok",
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
    getRunsSummary.mockResolvedValue({ total: 1, ok: 0, error: 0, last_finished: null, last_status: null });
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
