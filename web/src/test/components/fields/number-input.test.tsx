import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { NumberInput } from "@/components/fields/number-input";

it("lets an owner replace a number before bounds and autosave apply", async () => {
  const commit = vi.fn();
  render(<NumberInput id="count" value={30} min={5} max={100} onCommit={commit} />);
  const field = screen.getByRole("spinbutton");
  await userEvent.clear(field);
  await userEvent.type(field, "12");
  expect(field).toHaveValue(12);
  expect(commit).not.toHaveBeenCalled();
  await userEvent.tab();
  expect(commit).toHaveBeenCalledWith(12);
});
it("does not save an empty draft", async () => {
  const commit = vi.fn();
  render(<NumberInput id="count" value={30} min={5} max={100} onCommit={commit} />);
  await userEvent.clear(screen.getByRole("spinbutton"));
  await userEvent.tab();
  expect(commit).not.toHaveBeenCalled();
  expect(screen.getByRole("spinbutton")).toHaveValue(30);
});
it.each([
  { name: "above the maximum", typed: "500", step: 1, saved: 100 },
  { name: "below the minimum", typed: "2", step: 1, saved: 5 },
  { name: "between two steps", typed: "7.3", step: 0.5, saved: 7.5 },
])("saves a value $name as the nearest one allowed", async ({ typed, step, saved }) => {
  const commit = vi.fn();
  render(<NumberInput id="count" value={30} min={5} max={100} step={step} onCommit={commit} />);
  const field = screen.getByRole("spinbutton");
  await userEvent.clear(field);
  await userEvent.type(field, typed);
  await userEvent.tab();
  expect(commit).toHaveBeenCalledWith(saved);
});

it.each([
  { name: "a blank box is none", typed: "", saved: null },
  { name: "a fraction keeps one decimal", typed: "7.34", saved: 7.3 },
])("saves an optional number: $name", async ({ typed, saved }) => {
  const commit = vi.fn();
  render(<NumberInput optional aria-label="Rating" value={5} min={0} max={10} step={0.1} onCommit={commit} />);
  const field = screen.getByRole("spinbutton");
  await userEvent.clear(field);
  if (typed) await userEvent.type(field, typed);
  await userEvent.tab();
  expect(commit.mock.calls).toEqual([[saved]]);
});
describe("NumberInput and a value changed from outside", () => {
  function Outside() {
    const [value, setValue] = useState(7);
    return (
      <>
        <NumberInput id="days" aria-label="Days" value={value} min={1} max={90} onCommit={setValue} />
        <button type="button" onClick={() => setValue(30)}>
          Discard
        </button>
      </>
    );
  }

  it("shows the value again when it is changed from outside", async () => {
    render(<Outside />);
    const days = screen.getByLabelText("Days");
    await userEvent.clear(days);
    await userEvent.type(days, "12");

    await userEvent.click(screen.getByRole("button", { name: "Discard" }));

    expect(days).toHaveValue(30);
  });

  it("keeps what is being typed", async () => {
    render(<Outside />);
    const days = screen.getByLabelText("Days");

    await userEvent.clear(days);
    expect(days).toHaveValue(null);
    await userEvent.type(days, "45");

    expect(days).toHaveValue(45);
  });
});
