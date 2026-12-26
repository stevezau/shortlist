import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { RecentRuns } from "@/components/user-detail/recent-runs";
import type * as ApiModule from "@/lib/api";
import type { UserRunSummary } from "@/lib/types";

const failed: UserRunSummary = {
  run_id: 42,
  started_at: "2026-07-28T19:30:00Z",
  finished_at: "2026-07-28T19:39:00Z",
  status: "error",
  error: "PlexError: library not shared",
  reason: "",
  duration_ms: 1000,
  run_status: "ok",
  dry_run: false,
  diff: { added: [], removed: [] },
  picks: [],
};

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUserRuns: () => Promise.resolve([failed]),
      getUserRunsSummary: () => Promise.resolve({ included: 1, total: 1 }),
    },
  };
});

describe("RecentRuns", () => {
  it("says a run failed for this person, and shows the error to report", async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <RecentRuns userId={7} userSlug="casey" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("PlexError: library not shared")).toBeInTheDocument();
    expect(screen.getByText(/include this error when reporting it/i)).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
  });
});
