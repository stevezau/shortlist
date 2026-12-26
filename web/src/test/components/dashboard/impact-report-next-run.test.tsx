import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";

import { ImpactReport } from "@/components/dashboard/impact-report";
import type * as ApiModule from "@/lib/api";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const { effectivenessReport, reportCoverage, reportOverall } = await import("@/test/support/report-builders");
  const soon = new Date(Date.now() + 3 * 3_600_000).toISOString();
  return {
    ...actual,
    api: {
      ...actual.api,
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

it("says how many people the next run builds rows for", async () => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ImpactReport />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByText("The next run builds rows for 3 people")).toBeInTheDocument();
});
