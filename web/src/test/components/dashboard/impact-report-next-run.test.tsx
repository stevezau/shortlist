import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import { ImpactReport } from "@/components/dashboard/impact-report";
import type * as ApiModule from "@/lib/api";

const { getSettings, getUsers } = vi.hoisted(() => ({ getSettings: vi.fn(), getUsers: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const { effectivenessReport, reportCoverage, reportOverall } = await import("@/test/support/report-builders");
  const soon = new Date(Date.now() + 3 * 3_600_000).toISOString();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSettings,
      getUsers,
      getDeletedRows: () => Promise.resolve([]),
      getSchedule: () =>
        Promise.resolve({ jobs: [], rows: [{ cron: "30 3 * * *", next_run: soon, type: "cron", rows: [] }] }),
      // Rows delivered and nothing watched: the state that shows "What happens next".
      getReport: () =>
        Promise.resolve(
          effectivenessReport({
            overall: reportOverall({ delivered: 10, landing: { ...reportOverall().landing, rate: null } }),
            coverage: reportCoverage({ users_enabled: 3, users_total: 3, users_with_picks: 3, users_watched: 0, users_idle: 3 }),
            runs: { ...effectivenessReport().runs, total: 1, in_window: 1 },
            since: "2026-06-29T00:00:00Z",
            first_pick: "2026-07-01T00:00:00Z",
          }),
        ),
    },
  };
});

beforeEach(() => {
  getSettings.mockReset().mockResolvedValue({});
  getUsers.mockReset().mockResolvedValue([]);
});

function renderReport() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ImpactReport />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("says how many people the next run builds rows for", async () => {
  getUsers.mockRejectedValue(new Error("no"));
  getSettings.mockResolvedValue({});
  renderReport();

  expect(await screen.findByText("The next run builds rows for 3 people")).toBeInTheDocument();
});

it("leaves out people who get no row", async () => {
  getSettings.mockResolvedValue({});
  const on = { enabled: true, departed: false, prefs: {} };
  getUsers.mockResolvedValue([
    { id: 1, username: "a", ...on },
    { id: 2, username: "b", ...on, prefs: { paused: true } },
    { id: 3, username: "c", ...on, restricted: true, restriction_profile: "older_kid" },
  ]);
  renderReport();

  expect(await screen.findByText("The next run builds rows for 1 person")).toBeInTheDocument();
});

it("while everyone is paused says so in place of the next run", async () => {
  getSettings.mockResolvedValue({ paused_all: true });
  renderReport();

  expect(await screen.findByText("Everyone is paused, so no rows build.")).toBeInTheDocument();
  expect(screen.queryByText(/The next run builds/)).not.toBeInTheDocument();
});
