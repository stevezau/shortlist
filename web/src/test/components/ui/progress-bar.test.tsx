import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ProgressBar } from "@/components/ui/progress-bar";

const widths = () => [...screen.getByRole("progressbar").children].map((one) => (one as HTMLElement).style.width);

describe("ProgressBar", () => {
  it("draws the steps in progress after the done ones, without counting them as done", () => {
    render(<ProgressBar done={2} total={10} active={3} label="People done" />);

    expect(widths()).toEqual(["20%", "30%"]);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "20");
  });

  it("never fills past the end", () => {
    render(<ProgressBar done={8} total={10} active={5} label="People done" />);

    expect(widths()).toEqual(["80%", "20%"]);
  });

  it("draws one fill when nothing is in progress", () => {
    render(<ProgressBar done={2} total={10} label="People done" />);

    expect(widths()).toEqual(["20%"]);
  });
});
