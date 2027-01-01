import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RunsPage } from "@/pages/runs";
import { renderWithProviders } from "@/test/support/render-app";

const { cancelRun } = vi.hoisted(() => ({ cancelRun: vi.fn(async () => ({})) }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getRuns: async () => [
        {
          id: 7,
          trigger: "manual",
          status: "running",
          started_at: "2026-07-15T04:18:00Z",
          began_at: "2026-07-15T04:18:00Z",
          finished_at: null,
          dry_run: false,
          stats: {},
        },
      ],
      getJobs: async () => [],
      getNotifications: async () => ({ notifications: [], dismissed: [] }),
      getRunsSummary: async () => ({ total: 1, ok: 0, error: 0, last_finished: null, last_status: null, warned: 0, newest_warned: null, unresolved: null }),
      getSchedule: async () => ({ rows: [], jobs: [] }),
      listCollections: async () => [],
      cancelRun,
    },
  };
});

it("stops the run on that line and holds its button at Stopping…", async () => {
  renderWithProviders(<RunsPage />);

  await userEvent.click(await screen.findByRole("button", { name: "Stop run" }));

  expect(cancelRun).toHaveBeenCalledWith(7);
  expect(await screen.findByRole("button", { name: /Stopping…/ })).toBeDisabled();
});
