/** The simple formatting the email's own words take: what a toolbar button does to a selection. */
export type Format =
  "bold" | "italic" | "link" | "list" | "heading" | "highlight" | "button" | "divider" | "picture" | "table";

/** Where a line sits. Anything but `left` is typed as arrows round the whole line. */
export type Align = "left" | "centre" | "right" | "justify";

export interface Edit {
  value: string;
  /** What is selected afterwards. */
  start: number;
  end: number;
}

const ADDRESS = "https://";
const TABLE = "| Name | What it is |\n| --- | --- |\n| First | A few words |";

function wrap(value: string, start: number, end: number, mark: string): Edit {
  const inner = value.slice(start, end);
  return {
    value: `${value.slice(0, start)}${mark}${inner}${mark}${value.slice(end)}`,
    start: start + mark.length,
    end: end + mark.length,
  };
}

/** What starts a line of each kind. */
const LINE_MARKS = { list: "- ", heading: "## ", highlight: "> " } as const;

/** The whole lines a selection touches, each started with `mark`, or with it taken off if they all have it. */
function lines(value: string, start: number, end: number, mark: string): Edit {
  const from = value.lastIndexOf("\n", start - 1) + 1;
  const nextBreak = value.indexOf("\n", end);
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

const ARROWS = {
  centre: ["->", "<-"],
  right: ["->", "->"],
  justify: ["<-", "->"],
} as const;
const ALIGNED = /^(->|<-)\s+(.*\S)\s+(->|<-)$/;

/** Where `line` sits and its words without the arrows that put it there. Arrows that mean nothing are words. */
function aligned(line: string): [Align, string] {
  const found = ALIGNED.exec(line.trim());
  const kinds = Object.keys(ARROWS) as (keyof typeof ARROWS)[];
  const align = found && kinds.find((kind) => ARROWS[kind][0] === found[1] && ARROWS[kind][1] === found[3]);
  return align && found ? [align, found[2] ?? ""] : ["left", line];
}

/** The lines a selection touches: where they start and end in `value`, and each of them. */
function touched(value: string, start: number, end: number): [number, number, string[]] {
  const from = value.lastIndexOf("\n", start - 1) + 1;
  const nextBreak = value.indexOf("\n", end);
  const to = nextBreak === -1 ? value.length : nextBreak;
  return [from, to, value.slice(from, to).split("\n")];
}

/** Where every line the selection touches sits, or null when they do not agree. Empty lines say nothing. */
export function alignmentAt(value: string, start: number, end: number): Align | null {
  const [, , lines] = touched(value, start, end);
  const found = new Set(lines.filter((line) => line.trim()).map((line) => aligned(line)[0]));
  return found.size > 1 ? null : ([...found][0] ?? "left");
}

/** Every line the selection touches put where `align` says: its old arrows off, and new ones on unless it is left. */
export function applyAlign(align: Align, value: string, start: number, end: number): Edit {
  const [from, to, lines] = touched(value, start, end);
  const changed = lines
    .map((line) => {
      if (!line.trim()) return line;
      const words = aligned(line)[1];
      return align === "left" ? words : `${ARROWS[align][0]} ${words.trim()} ${ARROWS[align][1]}`;
    })
    .join("\n");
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
  const at = before.length + lead.length + (select ? text.indexOf(select) : text.length);
  return {
    value: `${before}${lead}${text}${trail}${after}`,
    start: at,
    end: at + select.length,
  };
}

/**
 * `value` with the selection formatted. A link, a button or a picture leaves its address selected, ready to be typed
 * over. A button, a divider, a picture and a table go on lines of their own, which is what makes them one.
 */
export function applyFormat(format: Format, value: string, start: number, end: number): Edit {
  if (format === "bold") return wrap(value, start, end, "**");
  if (format === "italic") return wrap(value, start, end, "*");
  if (format === "list" || format === "heading" || format === "highlight")
    return lines(value, start, end, LINE_MARKS[format]);
  // After what is selected: a divider and a table replace nothing.
  if (format === "divider") return ownLine(value, end, end, "---", "");
  if (format === "table") return ownLine(value, end, end, TABLE, "Name");
  if (format === "picture")
    return ownLine(value, start, end, `![${value.slice(start, end) || "What it shows"}](${ADDRESS})`, ADDRESS);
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
