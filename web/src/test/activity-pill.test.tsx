import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ActivityPill } from "@/components/layout/activity-pill";
import { FakeEventSource } from "@/test/fake-event-source";

vi.stubGlobal("EventSource", FakeEventSource);

function renderPill() {
  render(
    <MemoryRouter>
      <ActivityPill />
    </MemoryRouter>,
  );
}

function emit(type: string, data: unknown) {
  act(() => FakeEventSource.instances.at(-1)?.emit(type, data));
}

const STAGE = { seq: 1, run_id: 14, user: "sam", stage: "history", counts: {} };

describe("ActivityPill", () => {
  afterEach(() => vi.useRealTimers());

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
      "sam: writing the row to Plex: Because you watched Dune · TV Shows · adding 3 titles · removing 2 titles";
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

  it("stays for the next run when that starts before the last one has faded", () => {
    vi.useFakeTimers();
    renderPill();
    emit("run.finished", { run_id: 14, status: "ok" });

    emit("run.user.stage", STAGE);
    act(() => void vi.advanceTimersByTime(60_000));

    expect(screen.getByRole("link")).toHaveTextContent("sam: reading watch history");
  });
});
