import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { FirstRunPanel } from "@/components/dashboard/first-run-panel";
import type { User } from "@/lib/types";

describe("FirstRunPanel", () => {
  it("draws a face for each of two people who share a display name", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const twins = [
      { id: 1, username: "kit_a", display_name: "Kit" },
      { id: 2, username: "kit_b", display_name: "Kit" },
    ] as User[];

    render(
      <MemoryRouter>
        <FirstRunPanel people={twins} nextRun={undefined} pending={null} onRun={() => {}} />
      </MemoryRouter>,
    );

    // React reports two children sharing a key here, and may drop one of them on the next change.
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });
});
