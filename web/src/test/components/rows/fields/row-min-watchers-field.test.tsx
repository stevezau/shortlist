import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { MinWatchersField } from "@/components/rows/fields/row-min-watchers-field";
import { blankInput } from "@/lib/rows/collections";
import type { CollectionInput } from "@/lib/types";

function Harness() {
  const [input, setInput] = useState<CollectionInput>({ ...blankInput(), min_watchers: 2 });
  return (
    <>
      <MinWatchersField input={input} set={(patch) => setInput((prev) => ({ ...prev, ...patch }))} users={[]} />
      <output>{input.min_watchers}</output>
    </>
  );
}

function renderField() {
  render(<Harness />);
  return { box: screen.getByRole("spinbutton"), saved: () => screen.getByRole("status").textContent };
}

describe("Only titles watched by at least", () => {
  it("lets the number be cleared and retyped without jumping back to 2 mid-edit", async () => {
    const { box, saved } = renderField();

    await userEvent.clear(box);
    expect(box).toHaveValue(null);
    await userEvent.type(box, "3");
    await userEvent.tab();

    expect(box).toHaveValue(3);
    expect(saved()).toBe("3");
  });

  it.each([
    ["1", "2"],
    ["80", "50"],
  ])("holds %s to the box's limits, giving %s, on Enter", async (typed, kept) => {
    const { box, saved } = renderField();

    await userEvent.clear(box);
    await userEvent.type(box, `${typed}{Enter}`);

    expect(saved()).toBe(kept);
  });

  it("takes a spinner click made without focus at once", () => {
    const { box, saved } = renderField();

    fireEvent.change(box, { target: { value: "4" } });

    expect(saved()).toBe("4");
  });
});
