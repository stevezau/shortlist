import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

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

  it("reads correctly for the global default", () => {
    render(<IdleHoldField id="hold" value={7} cadence={7} scope="global" onChange={() => {}} />);
    expect(screen.getByText(/^No effect: rows on this cadence already refresh every 7 days, before a 7-day hold can apply/)).toBeInTheDocument();
  });
});
