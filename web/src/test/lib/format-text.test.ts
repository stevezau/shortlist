import { describe, expect, it } from "vitest";

import { applyFormat } from "@/lib/format-text";

describe("formatting what is selected in a text box", () => {
  it.each([
    ["bold", "**new**"],
    ["italic", "*new*"],
  ] as const)("wraps the selection for %s and keeps it selected", (format, written) => {
    const edit = applyFormat(format, "Three new films", 6, 9);
    expect(edit.value).toBe(`Three ${written} films`);
    expect(edit.value.slice(edit.start, edit.end)).toBe("new");
  });

  it.each([
    ["bold", "italic"],
    ["italic", "bold"],
  ] as const)("puts %s and then %s on one word", (first, second) => {
    const once = applyFormat(first, "Three new films", 6, 9);
    expect(applyFormat(second, once.value, once.start, once.end).value).toBe("Three ***new*** films");
  });

  it("leaves the space a double-click takes outside the marks", () => {
    const edit = applyFormat("bold", "Three new films", 6, 10);
    expect(edit.value).toBe("Three **new** films");
    expect(edit.value.slice(edit.start, edit.end)).toBe("new");
  });

  it("marks each selected line's words, not what starts the line or an empty one", () => {
    expect(applyFormat("bold", "- One\n\n# Two", 0, 12).value).toBe("- **One**\n\n# **Two**");
  });

  it("does not touch the line after one selected with its line break", () => {
    expect(applyFormat("list", "One\nTwo", 0, 4).value).toBe("- One\nTwo");
  });

  it("makes a link of the selection and selects its address, ready to type over", () => {
    const edit = applyFormat("link", "See our page", 8, 12);
    expect(edit.value).toBe("See our [page](https://)");
    expect(edit.value.slice(edit.start, edit.end)).toBe("https://");
  });

  it.each([
    ["list", "- "],
    ["heading", "# "],
  ] as const)("starts every line a %s touches with its mark, and takes it off again", (format, mark) => {
    const marked = applyFormat(format, "Hello\nOne\nTwo\nBye", 8, 11);
    expect(marked.value).toBe(`Hello\n${mark}One\n${mark}Two\nBye`);
    expect(applyFormat(format, marked.value, marked.start, marked.end).value).toBe("Hello\nOne\nTwo\nBye");
  });

  it("puts a button on a line of its own, with its address selected", () => {
    const edit = applyFormat("button", "Go to our page now", 6, 14);
    expect(edit.value).toBe("Go to \n[our page](https://)\n now");
    expect(edit.value.slice(edit.start, edit.end)).toBe("https://");
    expect(applyFormat("button", "", 0, 0).value).toBe("[Button](https://)");
  });

  it("puts the marks at the cursor when nothing is selected", () => {
    expect(applyFormat("bold", "Hi", 2, 2)).toEqual({
      value: "Hi****",
      start: 4,
      end: 4,
    });
    expect(applyFormat("list", "", 0, 0).value).toBe("- ");
  });
});
