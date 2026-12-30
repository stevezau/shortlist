import { describe, expect, it } from "vitest";

import { insertSnippet, lineStart, loopSnippet, valueSnippet } from "@/lib/template-insert";

describe("inserting into a template", () => {
  it("replaces the selection with a value and puts the cursor after it", () => {
    const { value, cursor } = insertSnippet("Hi NAME!", 3, 7, valueSnippet("user"));

    expect(value).toBe("Hi {{ user }}!");
    expect(value.slice(cursor)).toBe("!");
  });

  it("puts the cursor inside a loop", () => {
    const { value, cursor } = insertSnippet("ab", 1, 1, loopSnippet("ask"));

    expect(value).toBe("a{% for t in ask %}\n\n{% endfor %}b");
    expect(value.slice(cursor)).toBe("\n{% endfor %}b");
  });

  it("finds where a line starts", () => {
    expect(lineStart("one\ntwo\nthree", 3)).toBe(8);
    expect(lineStart("one\ntwo", 1)).toBe(0);
    expect(lineStart("one\ntwo", 9)).toBe(4);
  });
});
