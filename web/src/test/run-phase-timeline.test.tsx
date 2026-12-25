import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { RunPhaseTimeline } from "@/components/runs/run-phase-timeline";
import type { RunLogEntry } from "@/lib/types";

function phase(seq: number, stage: string, ts: string): RunLogEntry {
  return { seq, ts, run_id: 5, user: "Shortlist", stage, counts: {}, level: "info" };
}

describe("RunPhaseTimeline", () => {
  it("writes a long phase in the same style as the total above it", async () => {
    render(
      <RunPhaseTimeline
        entries={[
          phase(0, "users_done", "2026-09-23T02:00:00Z"),
          phase(1, "filters", "2026-09-23T02:00:00Z"),
          phase(2, "promoting", "2026-09-23T02:02:05Z"),
          phase(3, "finished", "2026-09-23T02:02:50Z"),
        ]}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: /Where the time went/ }));

    expect(screen.getByText("2m 5s")).toBeInTheDocument();
    expect(screen.getByText("45.0s")).toBeInTheDocument();
    expect(screen.queryByText("125s")).not.toBeInTheDocument();
  });
});
