import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { FormatTextarea } from "@/components/fields/format-textarea";

function Box({ start = "Three new films", maxLength = 600 }: { start?: string; maxLength?: number }) {
  const [value, setValue] = useState(start);
  return (
    <>
      <label htmlFor="box">Your message</label>
      <FormatTextarea id="box" label="Your message" value={value} maxLength={maxLength} onValueChange={setValue} />
    </>
  );
}

const box = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your message" });
const press = (name: string) =>
  userEvent.click(within(screen.getByRole("group", { name: "Format Your message" })).getByRole("button", { name }));

describe("a text box with formatting buttons", () => {
  it("formats the selection, and leaves it selected in the box", async () => {
    render(<Box />);
    box().setSelectionRange(6, 9);

    await press("Bold");

    expect(box()).toHaveValue("Three **new** films");
    expect(box()).toHaveFocus();
    expect([box().selectionStart, box().selectionEnd]).toEqual([8, 11]);
  });

  it("has a button for italic, a link and a list, each reachable by keyboard", async () => {
    render(<Box start="" />);
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Bold" })).toHaveFocus();

    await press("Italic");
    expect(box()).toHaveValue("**");
    await userEvent.clear(box());
    await press("Link");
    expect(box()).toHaveValue("[](https://)");
    await userEvent.clear(box());
    await press("List");
    expect(box()).toHaveValue("- ");
  });

  it("has these six buttons and no others", async () => {
    render(<Box start="Line" />);
    expect(screen.getAllByRole("button").map((button) => button.getAttribute("aria-label"))).toEqual([
      "Bold",
      "Italic",
      "Link",
      "List",
      "Heading",
      "Button",
    ]);
    await press("Heading");
    expect(box()).toHaveValue("# Line");
    await userEvent.clear(box());
    await press("Button");
    expect(box()).toHaveValue("[Button](https://)");
  });

  it("leaves the words alone when the marks would not fit", async () => {
    render(<Box start="Full" maxLength={5} />);
    box().setSelectionRange(0, 4);
    await press("Bold");
    expect(box()).toHaveValue("Full");
  });
});
