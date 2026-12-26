import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ActivityFeed } from "@/components/jobs/activity-feed";
import type * as ApiModule from "@/lib/api";
import type { Job, JobCatalogEntry } from "@/lib/types";

const { getJobs } = vi.hoisted(() => ({ getJobs: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getJobs } };
});

function job(id: number, kind: string, status: Job["status"] = "done"): Job {
  return {
    id,
    kind,
    status,
    attempts: status === "failed" ? 3 : 1,
    max_attempts: 3,
    created_at: "2026-10-10T05:00:00Z",
    started_at: null,
    finished_at: null,
    detail: "",
    error: null,
    payload: {},
    result: {},
  };
}

const CATALOG = [
  { kind: "playback.credit", label: "Credit a finished playback" },
  { kind: "backup.take", label: "Back up" },
] as JobCatalogEntry[];

function renderFeed() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ActivityFeed catalog={CATALOG} />
    </QueryClientProvider>,
  );
}

describe("ActivityFeed repeats", () => {
  beforeEach(() => getJobs.mockReset());

  it("folds consecutive finished runs of one job into a single counted row that expands", async () => {
    getJobs.mockResolvedValue([
      job(6, "playback.credit"),
      job(5, "playback.credit"),
      job(4, "playback.credit"),
      job(3, "backup.take"),
      job(2, "playback.credit"),
    ]);
    renderFeed();
    const group = await screen.findByRole("button", { name: /Credit a finished playback 3 runs/ });
    // 1 group + the backup + the lone later credit: three rows, not five.
    expect(screen.getAllByText("Credit a finished playback")).toHaveLength(2);
    expect(group).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(group);
    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByText("Credit a finished playback")).toHaveLength(5);
  });

  it("never folds a failure into its neighbours", async () => {
    getJobs.mockResolvedValue([job(3, "playback.credit", "failed"), job(2, "playback.credit", "failed")]);
    renderFeed();
    expect(await screen.findAllByText("Credit a finished playback")).toHaveLength(2);
    expect(screen.queryByText(/\d runs/)).not.toBeInTheDocument();
  });
});

describe("ActivityFeed older jobs", () => {
  beforeEach(() => getJobs.mockReset());

  /** A server with 250 failed jobs (failures never fold), paged by the id below the last one shown. */
  const server = (_kind: unknown, limit: number, _status?: string, _routine?: boolean, beforeId = 251) =>
    Promise.resolve(
      Array.from({ length: Math.min(limit, beforeId - 1) }, (_, i) => job(beforeId - 1 - i, "backup.take", "failed")),
    );

  it("stops offering older jobs once the history ends", async () => {
    getJobs.mockImplementation(server);
    renderFeed();
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));
    await waitFor(() => expect(screen.getAllByText("Back up")).toHaveLength(200));
    await userEvent.click(screen.getByRole("button", { name: "Show older" }));

    await waitFor(() => expect(screen.getAllByText("Back up")).toHaveLength(250));
    expect(screen.queryByRole("button", { name: "Show older" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the list on screen while the older jobs load", async () => {
    getJobs.mockImplementation((...args: Parameters<typeof server>) =>
      args[4] === undefined ? server(...args) : new Promise(() => undefined),
    );
    renderFeed();
    await userEvent.click(await screen.findByRole("button", { name: "Show older" }));

    expect(screen.getAllByText("Back up")).toHaveLength(100);
  });
});
