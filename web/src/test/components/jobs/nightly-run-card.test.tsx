import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import { NightlyRunCard } from "@/components/jobs/nightly-run-card";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";

const { getSchedule, getRuns, startRun } = vi.hoisted(() => ({
  getSchedule: vi.fn(),
  getRuns: vi.fn(),
  startRun: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getSchedule, getRuns, startRun } };
});

function renderCard() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <NightlyRunCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  const soon = new Date(Date.now() + 3 * 3_600_000).toISOString();
  getSchedule.mockResolvedValue({
    jobs: [],
    rows: [{ cron: "30 3 * * *", next_run: soon, type: "cron", rows: [{ id: 1, name: "A", slug: "a" }, { id: 2, name: "B", slug: "b" }] }],
  });
  getRuns.mockResolvedValue([
    { id: 7, status: "ok", dry_run: false, finished_at: new Date().toISOString(), stats: {}, privacy: null },
  ]);
  startRun.mockResolvedValue({ run_id: 8 });
});

it("says when the rows run, and links the last run by its time", async () => {
  renderCard();

  expect(await screen.findByText(/Every day at 3:30 AM, next in/)).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Nightly rows run" })).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "Last run just now" })).toHaveAttribute("href", "/runs/7");
  expect(screen.getByRole("link", { name: "Change schedule" })).toHaveAttribute("href", "/rows");
});

it("starts a real run from Run now", async () => {
  renderCard();

  await userEvent.click(await screen.findByRole("button", { name: "Run now" }));

  expect(startRun).toHaveBeenCalledWith({});
});

it("names the last run's warnings the same way the dashboard and Runs list do", async () => {
  getRuns.mockResolvedValue([
    {
      id: 7,
      status: "ok",
      dry_run: false,
      finished_at: new Date().toISOString(),
      stats: {},
      privacy: { can_see_others: ["kid"], unreadable_filters: [], filters_not_enforced: [] },
    },
  ]);
  renderCard();

  const link = await screen.findByRole("link", { name: "Last run just now, 1 warning" });
  expect(link).not.toHaveClass("text-warning");
  expect(within(link).getByText("1 warning")).toHaveClass("text-warning");
});

it("says in red when the last run failed", async () => {
  getRuns.mockResolvedValue([
    { id: 7, status: "error", dry_run: false, finished_at: new Date().toISOString(), stats: {}, privacy: null },
  ]);
  renderCard();

  expect(await screen.findByRole("link", { name: "Last run failed just now" })).toHaveClass("text-destructive-text");
});

it("says when no row has a schedule", async () => {
  getSchedule.mockResolvedValue({ jobs: [], rows: [] });
  renderCard();

  expect(await screen.findByText("No row has a schedule")).toBeInTheDocument();
});

it("says the schedule could not be read", async () => {
  getSchedule.mockRejectedValue(new ApiError(500, "boom"));
  renderCard();

  expect(await screen.findByText("Couldn’t read the schedule")).toBeInTheDocument();
});

it("says why a run did not start", async () => {
  startRun.mockRejectedValue(new ApiError(503, "Plex is unreachable."));
  renderCard();

  await userEvent.click(await screen.findByRole("button", { name: "Run now" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Plex is unreachable.");
});
