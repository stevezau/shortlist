import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ActivityPill } from "@/components/layout/activity-pill";
import type * as ApiModule from "@/lib/api";
import type { api } from "@/lib/api";
import type { Run } from "@/lib/types";
import { FakeEventSource } from "@/test/support/fake-event-source";
import { makeUser } from "@/test/support/user-fixtures";

const { getRuns, getUsers } = vi.hoisted(() => ({
  getRuns: vi.fn<typeof api.getRuns>(),
  getUsers: vi.fn<typeof api.getUsers>(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getRuns: () => getRuns(), getUsers: () => getUsers() } };
});

vi.stubGlobal("EventSource", FakeEventSource);

function renderPill() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ActivityPill />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** A run as the list returns it, with only what the pill reads. */
function run(id: number, finishedAt: string | null): Run {
  return { id, finished_at: finishedAt } as Run;
}

function emit(type: string, data: unknown) {
  act(() => FakeEventSource.instances.at(-1)?.emit(type, data));
}

const STAGE = { seq: 1, run_id: 14, user: "sam", stage: "history", counts: {} };

describe("ActivityPill", () => {
  beforeEach(() => {
    getRuns.mockReset().mockResolvedValue([run(14, null)]);
    getUsers.mockReset().mockResolvedValue([]);
  });
  afterEach(() => vi.useRealTimers());

  it("names a person the way the rest of the app does, and anything else as sent", async () => {
    getUsers.mockResolvedValue([makeUser({ slug: "sam", display_name: "Sam Rivers" })]);
    renderPill();

    emit("run.user.stage", STAGE);

    expect(await screen.findByText("Sam Rivers: reading watch history")).toBeInTheDocument();

    emit("run.user.stage", { ...STAGE, user: "Movies" });

    expect(screen.getByRole("link")).toHaveTextContent("Movies: reading watch history");

    // The made-up person a row for everyone is built under.
    emit("run.user.stage", { ...STAGE, user: "shared_movie_night" });

    expect(screen.getByRole("link")).not.toHaveTextContent("shared_movie_night");
  });

  it("stops spinning when its run has ended without the finished event arriving", async () => {
    vi.useFakeTimers();
    renderPill();
    emit("run.user.stage", STAGE);
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByRole("link")).toHaveTextContent("sam: reading watch history");

    // A newer run waiting its turn must not keep the ended one on screen.
    getRuns.mockResolvedValue([run(15, null), run(14, "2026-12-25T03:00:00Z")]);
    await act(() => vi.advanceTimersByTimeAsync(5_100));

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("names the row, library and write a person is on, not just the phase", () => {
    renderPill();

    emit("run.user.stage", {
      seq: 1,
      run_id: 14,
      user: "sam",
      stage: "delivering",
      counts: { row: "Because you watched Dune", library: "TV Shows", adding: 3, removing: 2 },
    });

    const text =
      "sam: writing the row to Plex: Because you watched Dune, TV Shows, adding 3 titles, removing 2 titles";
    const pill = screen.getByRole("link");
    expect(pill).toHaveTextContent(text);
    // The sidebar truncates it; the full sentence stays one hover away.
    expect(pill).toHaveAttribute("title", text);
  });

  // The colour classes are all the pill has to tell a good ending from a bad one.
  it.each([
    ["ok", "run finished, ok", "border-success/40"],
    ["aborted", "run stopped", "border-success/40"],
    ["error", "run failed", "border-destructive/40"],
  ])("says how a run that ended %s went", (status, text, tone) => {
    renderPill();

    emit("run.finished", { run_id: 14, status });

    expect(screen.getByRole("link")).toHaveTextContent(text);
    expect(screen.getByRole("link")).toHaveClass(tone);
  });

  it("goes away a few seconds after a run ends", () => {
    vi.useFakeTimers();
    renderPill();
    emit("run.finished", { run_id: 14, status: "ok" });

    act(() => void vi.advanceTimersByTime(7_999));
    expect(screen.getByRole("link")).toBeInTheDocument();
    act(() => void vi.advanceTimersByTime(1));

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  // The stream replays nothing, so what the pill shows may be over by the time it is back.
  it("clears its step when the stream reconnects", () => {
    renderPill();
    emit("hello", {});
    emit("run.user.stage", STAGE);

    emit("hello", {});

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("stays for the next run when that starts before the last one has faded", () => {
    vi.useFakeTimers();
    renderPill();
    emit("run.finished", { run_id: 14, status: "ok" });

    emit("run.user.stage", STAGE);
    act(() => void vi.advanceTimersByTime(60_000));

    expect(screen.getByRole("link")).toHaveTextContent("sam: reading watch history");
  });
});
