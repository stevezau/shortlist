import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";

import { ImpactReport } from "@/components/dashboard/impact-report";
import type * as ApiModule from "@/lib/api";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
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
        Promise.resolve({
          overall: { delivered: 10, watched: 0, finished: 0, bounced: 0, dropped: 0, landing: { rate: null, matured_days: 30 } },
          coverage: { users_enabled: 3, users_total: 3, users_with_picks: 3, users_watched: 0, users_idle: 3 },
          runs: { total: 1, in_window: 1, errors_last: 0 },
          requests: { sent: 0, pending: 0, watched_after_sent: 0, old_unwatched: 0 },
          watch_sync: { last: null, next: null, live_since: null, live_down_since: null },
          trend: [],
          recent: [],
          per_row: [],
          per_user: [],
          top_titles: [],
          window_days: 30,
          since: "2026-06-29T00:00:00Z",
          first_pick: "2026-07-01T00:00:00Z",
        }),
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
