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

  it("has a button for every line style, named for what it makes", async () => {
    render(<Box start="Line" />);
    for (const [name, written] of [
      ["Heading", "## Line"],
      ["Highlight box", "> ## Line"],
      ["Divider", "> ## Line\n---"],
    ] as const) {
      await press(name);
      expect(box()).toHaveValue(written);
    }
    await userEvent.clear(box());
    await press("Button");
    expect(box()).toHaveValue("[Button](https://)");
    await userEvent.clear(box());
    await press("Picture");
    expect(box()).toHaveValue("![What it shows](https://)");
    await userEvent.clear(box());
    await press("Table");
    expect(box()).toHaveValue("| Name | What it is |\n| --- | --- |\n| First | A few words |");
    // Ten that format, and the one that opens the Align menu.
    expect(screen.getAllByRole("button")).toHaveLength(11);
  });

  it("has one Align menu that places the selected lines and shows where they sit", async () => {
    render(<Box start={"One\nTwo"} />);
    box().setSelectionRange(0, 7);

    await press("Align");
    const choices = () => screen.getAllByRole("menuitemradio");
    expect(choices().map((choice) => choice.textContent)).toEqual(["Left", "Centre", "Right", "Justify"]);
    expect(choices().map((choice) => choice.getAttribute("aria-checked"))).toEqual(["true", "false", "false", "false"]);
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Right" }));

    expect(box()).toHaveValue("-> One ->\n-> Two ->");
    expect(box()).toHaveFocus();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();

    // From the keyboard: open, see the one in use, move to another kind and choose it.
    screen.getByRole("button", { name: "Align" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("menuitemradio", { name: "Right" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("menuitemradio", { name: "Left" })).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(box()).toHaveValue("-> One <-\n-> Two <-");

    await press("Align");
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Left" }));
    expect(box()).toHaveValue("One\nTwo");
  });

  it("checks nothing in the Align menu when the selected lines sit in different places", async () => {
    render(<Box start={"-> One <-\nTwo"} />);
    box().setSelectionRange(0, 13);

    await press("Align");

    expect(screen.queryByRole("menuitemradio", { checked: true })).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Align" })).toHaveFocus();
  });

  it("leaves the words alone when the marks would not fit", async () => {
    render(<Box start="Full" maxLength={5} />);
    box().setSelectionRange(0, 4);
    await press("Bold");
    expect(box()).toHaveValue("Full");
  });
});
