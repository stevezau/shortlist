/** The simple formatting the email's own words take: what a toolbar button does to a selection. */
export type Format = "bold" | "italic" | "link" | "list" | "heading" | "button";

export interface Edit {
  value: string;
  /** What is selected afterwards. */
  start: number;
  end: number;
}

const ADDRESS = "https://";

/** The words of a line, without the mark that starts it and the spaces around them. */
const WORDS = /^(\s*(?:- |#{1,6} )?\s*)(.*?)(\s*)$/;

/** Each line's words between two marks: a mark with a space inside it, or one that spans lines, is only a star. */
function wrap(value: string, start: number, end: number, mark: string): Edit {
  const selected = value.slice(start, end);
  const replace = (changed: string, from: number, to: number): Edit => ({
    value: `${value.slice(0, start)}${changed}${value.slice(end)}`,
    start: start + from,
    end: start + to,
  });
  if (!selected.trim()) return replace(`${mark}${mark}${selected}`, mark.length, mark.length);
  const changed = selected
    .split("\n")
    .map((line) =>
      line.replace(WORDS, (whole, lead: string, words: string, tail: string) =>
        words ? `${lead}${mark}${words}${mark}${tail}` : whole,
      ),
    )
    .join("\n");
  if (selected.includes("\n")) return replace(changed, 0, changed.length);
  const from = changed.indexOf(mark) + mark.length;
  return replace(changed, from, changed.lastIndexOf(mark));
}

/** What starts a line of each kind. */
const LINE_MARKS = { list: "- ", heading: "# " } as const;

/** The whole lines a selection touches, each started with `mark`, or with it taken off if they all have it. */
function lines(value: string, start: number, end: number, mark: string): Edit {
  const from = value.lastIndexOf("\n", start - 1) + 1;
  // A line selected with its line break does not touch the next one.
  const last = end > start && value[end - 1] === "\n" ? end - 1 : end;
  const nextBreak = value.indexOf("\n", last);
  const to = nextBreak === -1 ? value.length : nextBreak;
  const touched = value.slice(from, to).split("\n");
  const marked = touched.every((line) => line.startsWith(mark));
  const changed = touched.map((line) => (marked ? line.slice(mark.length) : `${mark}${line}`)).join("\n");
  return {
    value: value.slice(0, from) + changed + value.slice(to),
    start: from,
    end: from + changed.length,
  };
}

/** `text` on a line of its own in place of the selection, with `select` of it selected afterwards. */
function ownLine(value: string, start: number, end: number, text: string, select: string): Edit {
  const before = value.slice(0, start);
  const after = value.slice(end);
  const lead = before === "" || before.endsWith("\n") ? "" : "\n";
  const trail = after === "" || after.startsWith("\n") ? "" : "\n";
  const at = before.length + lead.length + text.indexOf(select);
  return {
    value: `${before}${lead}${text}${trail}${after}`,
    start: at,
    end: at + select.length,
  };
}

/**
 * `value` with the selection formatted. A link or a button leaves its address selected, ready to be typed over. A
 * button goes on a line of its own, which is what makes it one.
 */
export function applyFormat(format: Format, value: string, start: number, end: number): Edit {
  if (format === "bold") return wrap(value, start, end, "**");
  if (format === "italic") return wrap(value, start, end, "*");
  if (format === "list" || format === "heading") return lines(value, start, end, LINE_MARKS[format]);
  if (format === "button")
    return ownLine(value, start, end, `[${value.slice(start, end) || "Button"}](${ADDRESS})`, ADDRESS);
  const opening = `[${value.slice(start, end)}](`;
  const at = start + opening.length;
  return {
    value: `${value.slice(0, start)}${opening}${ADDRESS})${value.slice(end)}`,
    start: at,
    end: at + ADDRESS.length,
  };
}
