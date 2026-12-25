import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ActivityFeed } from "@/components/jobs/activity-feed";
import type * as Api from "@/lib/api";
import type { Job } from "@/lib/types";

const { getJobs } = vi.hoisted(() => ({ getJobs: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: { getJobs } };
});

/** A page of failed jobs with ids counting down from `newest`. A failed job is never folded away. */
function page(newest: number, size = 100): Job[] {
  return Array.from({ length: size }, (_, i) => ({
    id: newest - i,
    kind: "sync.users",
    status: "failed",
    attempts: 3,
    max_attempts: 3,
    detail: "",
    error: "plex.tv unreachable",
    payload: {},
    result: {},
    created_at: "2026-07-28T10:00:00Z",
    started_at: null,
    finished_at: null,
  }));
}

function renderFeed() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ActivityFeed catalog={[]} />
    </QueryClientProvider>,
  );
}

describe("ActivityFeed", () => {
  beforeEach(() => getJobs.mockReset());

  it("pages back past the server's limit with a cursor", async () => {
    getJobs.mockImplementation((_kind, _limit, _status, _routine, beforeId?: number) =>
      Promise.resolve(page(beforeId === undefined ? 1000 : beforeId - 1, beforeId === 801 ? 3 : 100)),
    );
    renderFeed();

    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));
    await waitFor(() => expect(getJobs).toHaveBeenLastCalledWith(undefined, 100, undefined, false, 901));
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));

    await waitFor(() => expect(getJobs).toHaveBeenLastCalledWith(undefined, 100, undefined, false, 801));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Show older" })).not.toBeInTheDocument());
  });

  it("asks the server for the jobs in flight", async () => {
    getJobs.mockResolvedValue([]);
    renderFeed();

    await userEvent.click(await screen.findByRole("button", { name: "In flight" }));

    await waitFor(() => expect(getJobs).toHaveBeenLastCalledWith(undefined, 100, "active", false, undefined));
    expect(await screen.findByText("No jobs in flight.")).toBeInTheDocument();
  });
});
