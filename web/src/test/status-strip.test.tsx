import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StatusCell, StatusRow, StatusStrip } from "@/components/status-strip";

describe("StatusRow", () => {
  it("stacks one cell per row on a phone and goes two across from sm", () => {
    render(
      <StatusStrip label="Status">
        <StatusRow>
          <StatusCell label="A" value="1" />
        </StatusRow>
      </StatusStrip>,
    );
    const row = screen.getByText("A").closest(".grid");
    expect(row).toHaveClass("grid-cols-1", "sm:grid-cols-2");
    expect(row).not.toHaveClass("grid-cols-2");
  });
});
