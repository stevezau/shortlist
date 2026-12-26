import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { useNumberBuffer } from "@/lib/hooks/use-number-buffer";

function Box({ value, onCommit }: { value: number | null; onCommit: (typed: string) => void }) {
  return <input type="number" aria-label="Count" {...useNumberBuffer(value, onCommit)} />;
}

const box = () => screen.getByRole("spinbutton", { name: "Count" });

describe("useNumberBuffer", () => {
  it("holds what is typed until the box is left, then commits it once", async () => {
    const onCommit = vi.fn();
    render(<Box value={5} onCommit={onCommit} />);

    await userEvent.clear(box());
    await userEvent.type(box(), "12");
    expect(onCommit).not.toHaveBeenCalled();
    await userEvent.tab();

    expect(onCommit.mock.calls).toEqual([["12"]]);
  });

  it("commits on Enter, and leaving afterwards commits nothing more", async () => {
    const onCommit = vi.fn();
    render(<Box value={5} onCommit={onCommit} />);

    await userEvent.clear(box());
    await userEvent.type(box(), "12{Enter}");
    await userEvent.tab();

    expect(onCommit.mock.calls).toEqual([["12"]]);
  });

  it("commits at once a change made while the box does not have focus", () => {
    const onCommit = vi.fn();
    render(<Box value={5} onCommit={onCommit} />);

    fireEvent.change(box(), { target: { value: "6" } });

    expect(onCommit.mock.calls).toEqual([["6"]]);
  });

  it("commits nothing for a box that is only tabbed through", async () => {
    const onCommit = vi.fn();
    render(<Box value={5} onCommit={onCommit} />);

    await userEvent.click(box());
    await userEvent.tab();

    expect(onCommit).not.toHaveBeenCalled();
  });

  it("shows a value changed elsewhere, and an empty box for no value", () => {
    const { rerender } = render(<Box value={5} onCommit={vi.fn()} />);

    rerender(<Box value={8} onCommit={vi.fn()} />);
    expect(box()).toHaveValue(8);
    rerender(<Box value={null} onCommit={vi.fn()} />);
    expect(box()).toHaveValue(null);
  });
});
