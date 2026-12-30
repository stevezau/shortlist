import { describe, expect, it } from "vitest";

import { alignmentAt, applyAlign, applyFormat } from "@/lib/format-text";

describe("formatting what is selected in a text box", () => {
  it.each([
    ["bold", "**new**"],
    ["italic", "*new*"],
  ] as const)("wraps the selection for %s and keeps it selected", (format, written) => {
    const edit = applyFormat(format, "Three new films", 6, 9);
    expect(edit.value).toBe(`Three ${written} films`);
    expect(edit.value.slice(edit.start, edit.end)).toBe("new");
  });

  it("makes a link of the selection and selects its address, ready to type over", () => {
    const edit = applyFormat("link", "See our page", 8, 12);
    expect(edit.value).toBe("See our [page](https://)");
    expect(edit.value.slice(edit.start, edit.end)).toBe("https://");
  });

  it("starts every line the selection touches with a dash, and takes the dashes off again", () => {
    const listed = applyFormat("list", "Hello\nOne\nTwo\nBye", 8, 11);
    expect(listed.value).toBe("Hello\n- One\n- Two\nBye");
    expect(applyFormat("list", listed.value, listed.start, listed.end).value).toBe("Hello\nOne\nTwo\nBye");
  });

  it.each([
    ["heading", "## "],
    ["highlight", "> "],
  ] as const)("starts the lines of a %s with its mark, and takes it off again", (format, mark) => {
    const marked = applyFormat(format, "One\nTwo", 0, 7);
    expect(marked.value).toBe(`${mark}One\n${mark}Two`);
    expect(applyFormat(format, marked.value, marked.start, marked.end).value).toBe("One\nTwo");
  });

  it("puts every line the selection touches between the arrows that place it, and left takes them off", () => {
    const centred = applyAlign("centre", "One\n## Two\nThree", 1, 9);
    expect(centred.value).toBe("-> One <-\n-> ## Two <-\nThree");
    expect(centred.value.slice(centred.start, centred.end)).toBe("-> One <-\n-> ## Two <-");
    expect(applyAlign("left", centred.value, centred.start, centred.end).value).toBe("One\n## Two\nThree");
    expect(applyAlign("right", "One", 0, 0).value).toBe("-> One ->");
    expect(applyAlign("justify", "One", 0, 0).value).toBe("<- One ->");
  });

  it("changes one kind for another without nesting, and leaves empty lines alone", () => {
    const mixed = "-> One <-\n\n<- Two ->\nThree\n-> Four ->";
    expect(applyAlign("right", mixed, 0, mixed.length).value).toBe("-> One ->\n\n-> Two ->\n-> Three ->\n-> Four ->");
    expect(applyAlign("left", mixed, 0, mixed.length).value).toBe("One\n\nTwo\nThree\nFour");
    expect(applyAlign("centre", "", 0, 0).value).toBe("");
  });

  it("leaves arrows that place nothing as the words they are", () => {
    expect(applyAlign("left", "a -> b\n<- c <-", 0, 14).value).toBe("a -> b\n<- c <-");
    expect(applyAlign("centre", "a -> b", 0, 0).value).toBe("-> a -> b <-");
  });

  it("says where the selected lines sit, or that they do not agree", () => {
    const text = "-> One <-\n-> Two <-\n\nThree\n-> Four ->\n<- Five ->\n<- Six <-";
    expect(alignmentAt(text, 0, 15)).toBe("centre");
    expect(alignmentAt(text, 0, 23)).toBeNull();
    expect(alignmentAt(text, 22, 22)).toBe("left");
    expect(alignmentAt(text, 30, 30)).toBe("right");
    expect(alignmentAt(text, 40, 40)).toBe("justify");
    expect(alignmentAt(text, text.length, text.length)).toBe("left");
    expect(alignmentAt("", 0, 0)).toBe("left");
  });

  it("puts a button on a line of its own, with its address selected", () => {
    const edit = applyFormat("button", "Go to our page now", 6, 14);
    expect(edit.value).toBe("Go to \n[our page](https://)\n now");
    expect(edit.value.slice(edit.start, edit.end)).toBe("https://");
    expect(applyFormat("button", "", 0, 0).value).toBe("[Button](https://)");
  });

  it("puts a divider on a line of its own and the cursor after it", () => {
    expect(applyFormat("divider", "One\nTwo", 3, 3)).toEqual({
      value: "One\n---\nTwo",
      start: 7,
      end: 7,
    });
    expect(applyFormat("divider", "One", 0, 3).value).toBe("One\n---");
  });

  it("puts a picture on a line of its own, described by the selection, with its address selected", () => {
    const edit = applyFormat("picture", "Our logo", 4, 8);
    expect(edit.value).toBe("Our \n![logo](https://)");
    expect(edit.value.slice(edit.start, edit.end)).toBe("https://");
  });

  it("starts a table under what is selected, with its first name selected", () => {
    const edit = applyFormat("table", "Hello", 0, 5);
    expect(edit.value).toBe("Hello\n| Name | What it is |\n| --- | --- |\n| First | A few words |");
    expect(edit.value.slice(edit.start, edit.end)).toBe("Name");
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
