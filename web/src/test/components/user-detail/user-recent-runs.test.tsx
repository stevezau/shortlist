import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RecentRuns } from "@/components/user-detail/recent-runs";
import type * as ApiModule from "@/lib/api";
import type { UserRunSummary } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";

const { getUserRuns, getUserRunsSummary } = vi.hoisted(() => ({
  getUserRuns: vi.fn(),
  getUserRunsSummary: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUserRuns: () => getUserRuns(),
      getUserRunsSummary: () => getUserRunsSummary(),
    },
  };
});

function run(patch: Partial<UserRunSummary> = {}): UserRunSummary {
  return {
    run_id: 42,
    started_at: "2026-07-28T19:30:00Z",
    finished_at: "2026-07-28T19:39:00Z",
    status: "ok",
    error: null,
    reason: "",
    duration_ms: 366_000,
    run_status: "ok",
    dry_run: false,
    diff: { added: ["A", "B"], removed: ["C"] },
    picks: [],
    ...patch,
  };
}

function renderRuns() {
  renderWithProviders(<RecentRuns userId={7} userSlug="casey" />);
}

describe("RecentRuns", () => {
  beforeEach(() => {
    getUserRuns.mockReset();
    getUserRunsSummary.mockReset();
    getUserRunsSummary.mockResolvedValue({ included: 1, total: 1 });
  });

  it("deep-links each run to this person's own panel", async () => {
    getUserRuns.mockResolvedValue([run()]);
    renderRuns();

    expect(
      await screen.findByRole("link", { name: /Run #42/ }),
    ).toHaveAttribute("href", "/runs/42?user=casey");
  });

  it("reads a skip as a deliberate outcome with its reason, not as a failure", async () => {
    getUserRuns.mockResolvedValue([
      run({ status: "skipped", reason: "no watch history yet", diff: {} }),
    ]);
    renderRuns();

    const badge = await screen.findByText("Skipped");
    expect(screen.getByText("no watch history yet")).toBeTruthy();
    // A skip is healthy — it must not be dressed as an error.
    expect(badge).not.toHaveClass("bg-destructive");
    expect(screen.queryByText(/Couldn’t build this person’s row/)).toBeNull();
  });

  it("counts the rows built and what was added and removed for them", async () => {
    const pick = (collection_slug: string, section_key: string) => ({ collection_slug, section_key });
    getUserRuns.mockResolvedValue([
      run({ picks: [pick("picked", "1"), pick("picked", "1"), pick("picked", "2")] as UserRunSummary["picks"] }),
    ]);
    renderRuns();

    const line = (await screen.findByRole("link", { name: /Run #42/ })).closest("tr") as HTMLElement;
    expect([...line.querySelectorAll("td")].slice(2).map((cell) => cell.textContent)).toEqual([
      "2 rows,",
      "2 added,",
      "1 removed",
    ]);
  });

  it("says no result for a run that went fine, and names a dry run", async () => {
    getUserRuns.mockResolvedValue([run({ dry_run: true })]);
    renderRuns();

    const line = (await screen.findByRole("link", { name: /Run #42/ })).closest("tr") as HTMLElement;
    expect(line.querySelectorAll("td")[1]).toHaveTextContent(/^Dry run$/);
  });

  it("says how many runs did NOT include this person", async () => {
    getUserRuns.mockResolvedValue([run()]);
    getUserRunsSummary.mockResolvedValue({ included: 6, total: 148 });
    renderRuns();

    // Without this, six entries read as "the server has only run six times".
    expect(
      await screen.findByText(/142 other runs didn’t include this person/i),
    ).toBeTruthy();
  });

  it("says nothing about other runs when this person was in all of them", async () => {
    getUserRuns.mockResolvedValue([run()]);
    getUserRunsSummary.mockResolvedValue({ included: 3, total: 3 });
    renderRuns();

    await screen.findByRole("link", { name: /Run #42/ });
    expect(screen.queryByText(/didn’t include this person/i)).toBeNull();
  });

  it("explains the empty state in terms of runs including them", async () => {
    getUserRuns.mockResolvedValue([]);
    renderRuns();

    expect(
      await screen.findByText(/No runs have included this person yet/i),
    ).toBeTruthy();
  });
});
