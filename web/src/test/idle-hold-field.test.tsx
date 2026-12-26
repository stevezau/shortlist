import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { IdleHoldField } from "@/components/settings/idle-hold-field";

describe("IdleHoldField no-effect line", () => {
  it("reads correctly for a row", () => {
    render(<IdleHoldField id="hold" value={7} cadence={7} onChange={() => {}} />);
    expect(
      screen.getByText(
        "No effect: this row already refreshes every 7 days, before a 7-day hold can apply. Set the hold above 7 days.",
      ),
    ).toBeInTheDocument();
  });

  it("says a row that never refreshes gets nothing from a hold", () => {
    render(<IdleHoldField id="hold" value={7} cadence={0} onChange={() => {}} />);
    expect(screen.getByText("No effect: this row never refreshes.")).toBeInTheDocument();
  });

  it("reads correctly for the global default", () => {
    render(<IdleHoldField id="hold" value={7} cadence={7} scope="global" onChange={() => {}} />);
    expect(screen.getByText(/^No effect: rows on this cadence already refresh every 7 days, before a 7-day hold can apply/)).toBeInTheDocument();
  });
});

describe("IdleHoldField counts of one", () => {
  it("says day, not days", () => {
    render(<IdleHoldField id="hold" value={1} cadence={1} onChange={() => {}} />);
    expect(screen.getByText("The row refreshes anyway after 1 day.")).toBeInTheDocument();
    expect(
      screen.getByText("No effect: this row already refreshes every 1 day, before a 1-day hold can apply. Set the hold above 1 day."),
    ).toBeInTheDocument();
  });
});

describe("IdleHoldField typed number", () => {
  it("is committed on Enter, like the other number boxes", async () => {
    const onChange = vi.fn();
    render(<IdleHoldField id="hold" value={7} onChange={onChange} />);
    const box = screen.getByRole("spinbutton", { name: /How long to hold a row/i });

    await userEvent.clear(box);
    await userEvent.type(box, "21{Enter}");

    expect(onChange).toHaveBeenCalledWith(21);
  });
});
