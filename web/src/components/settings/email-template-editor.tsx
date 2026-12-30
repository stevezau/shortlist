import { forwardRef, useLayoutEffect, useMemo, useRef } from "react";

import { highlight, HIGHLIGHT_LIMIT, type TokenKind } from "@/lib/template-highlight";
import { cn } from "@/lib/utils";

/** The height of one line, which the gutter, the colours and the text share. */
export const EDITOR_LINE_PX = 20;

const COLOURS: Record<Exclude<TokenKind, null>, string> = {
  tag: "text-chart",
  value: "text-warning",
  block: "text-support",
  comment: "text-muted-foreground",
};

/** What the colours and the text must have alike, or they drift apart. */
const TEXT = "m-0 whitespace-pre p-3 font-mono text-xs leading-5 tracking-normal [tab-size:2]";

function Gutter({ lines, marked }: { lines: number; marked: number | null }) {
  const numbers = (from: number, to: number) =>
    Array.from({ length: Math.max(0, to - from + 1) }, (_, index) => from + index).join("\n");
  if (marked === null || marked > lines) return <>{numbers(1, lines)}</>;
  return (
    <>
      {marked > 1 && `${numbers(1, marked - 1)}\n`}
      <b className="bg-destructive/20 font-semibold text-destructive-text">{marked}</b>
      {marked < lines && `\n${numbers(marked + 1, lines)}`}
    </>
  );
}

/**
 * A plain text box with line numbers and colouring. The colours are a copy of the text drawn behind a box whose own
 * text is see-through. Nothing wraps, and Tab leaves the box as it does any other.
 */
export const TemplateEditor = forwardRef<
  HTMLTextAreaElement,
  {
    id: string;
    value: string;
    readOnly: boolean;
    /** The line with a mistake, or null. */
    markedLine: number | null;
    describedBy?: string;
    onChange: (value: string) => void;
  }
>(({ id, value, readOnly, markedLine, describedBy, onChange }, ref) => {
  const colours = useRef<HTMLPreElement>(null);
  const gutter = useRef<HTMLPreElement>(null);
  const tokens = useMemo(() => (value.length > HIGHLIGHT_LIMIT ? null : highlight(value)), [value]);
  const lines = useMemo(() => value.split("\n").length, [value]);
  const scrolled = useRef({ left: 0, top: 0 });
  const follow = () => {
    const { left, top } = scrolled.current;
    if (colours.current) colours.current.style.transform = `translate(${-left}px, ${-top}px)`;
    if (gutter.current) gutter.current.style.transform = `translateY(${-top}px)`;
  };
  // Colouring drawn afresh starts where the text is.
  useLayoutEffect(follow);

  return (
    <div className="flex h-96 min-w-0 overflow-hidden border-t bg-background">
      <div aria-hidden="true" className="min-w-10 shrink-0 overflow-hidden border-r text-right text-faint-foreground">
        <pre ref={gutter} className={cn(TEXT, "px-2")}>
          <Gutter lines={lines} marked={markedLine} />
        </pre>
      </div>
      <div className="relative min-w-0 flex-1">
        {tokens && (
          <div aria-hidden="true" className="pointer-events-none absolute inset-0 overflow-hidden">
            <pre ref={colours} className={cn(TEXT, "w-max text-foreground")}>
              {tokens.map((token, index) =>
                token.kind ? (
                  <span key={index} className={COLOURS[token.kind]}>
                    {token.text}
                  </span>
                ) : (
                  token.text
                ),
              )}
              {"\n"}
            </pre>
          </div>
        )}
        <textarea
          ref={ref}
          id={id}
          value={value}
          readOnly={readOnly}
          wrap="off"
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          aria-describedby={describedBy}
          className={cn(
            TEXT,
            "absolute inset-0 h-full w-full resize-none overflow-auto border-0 bg-transparent caret-primary focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring focus-visible:ring-offset-0",
            tokens ? "text-transparent" : "text-foreground",
          )}
          onChange={(event) => onChange(event.target.value)}
          onScroll={(event) => {
            scrolled.current = { left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop };
            follow();
          }}
        />
      </div>
    </div>
  );
});
TemplateEditor.displayName = "TemplateEditor";
