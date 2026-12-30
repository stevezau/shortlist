/** Putting a value or a loop into the email template at the cursor. */

export interface Snippet {
  text: string;
  /** Where the cursor goes, counted from the start of `text`. */
  cursor: number;
}

/** `{{ name }}`, with the cursor after it. */
export function valueSnippet(name: string): Snippet {
  const text = `{{ ${name} }}`;
  return { text, cursor: text.length };
}

/** A loop over one list of titles, with the cursor on the empty line inside. */
export function loopSnippet(list: "ready" | "ask"): Snippet {
  const opening = `{% for t in ${list} %}\n`;
  return { text: `${opening}\n{% endfor %}`, cursor: opening.length };
}

/** `source` with the snippet in place of what is selected, and where the cursor lands. */
export function insertSnippet(source: string, start: number, end: number, snippet: Snippet) {
  return {
    value: source.slice(0, start) + snippet.text + source.slice(end),
    cursor: start + snippet.cursor,
  };
}

/** Where a line starts, counting lines from 1. */
export function lineStart(source: string, line: number): number {
  let at = 0;
  for (let current = 1; current < line; current += 1) {
    const next = source.indexOf("\n", at);
    if (next === -1) return at;
    at = next + 1;
  }
  return at;
}
