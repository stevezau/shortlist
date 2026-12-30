import { describe, expect, it } from "vitest";

import { highlight } from "@/lib/template-highlight";

describe("colouring a template", () => {
  it("names tags, values, blocks and comments, and loses no text", () => {
    const source = '<p class="a">{{ user }}</p>\n{% if a > 1 %}{# note #}{% endif %}';
    const tokens = highlight(source);

    expect(tokens.map((token) => token.text).join("")).toBe(source);
    expect(tokens.filter((token) => token.kind).map((token) => [token.kind, token.text])).toEqual([
      ["tag", "<p"],
      ["tag", ">"],
      ["value", "{{ user }}"],
      ["tag", "</p"],
      ["tag", ">"],
      ["block", "{% if a > 1 %}"],
      ["comment", "{# note #}"],
      ["block", "{% endif %}"],
    ]);
  });

  it("reads thousands of unclosed braces at once", () => {
    const source = "{{ {% {# ".repeat(10_000);
    const started = performance.now();

    expect(highlight(source).map((token) => token.text).join("")).toBe(source);
    expect(performance.now() - started).toBeLessThan(2_000);
  });
});
