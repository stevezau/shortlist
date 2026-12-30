import {
  AlignCenter,
  AlignJustify,
  AlignLeft,
  AlignRight,
  Bold,
  Heading,
  Image,
  Italic,
  Link2,
  List,
  Minus,
  RectangleHorizontal,
  Table,
  TextQuote,
} from "lucide-react";
import { Fragment, useLayoutEffect, useRef, useState } from "react";

import { OverflowMenu } from "@/components/rows/overflow-menu";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { type Align, alignmentAt, applyAlign, applyFormat, type Edit, type Format } from "@/lib/format-text";

/** Where the Align menu sits among the buttons: after the ones that style a line. */
const ALIGN_AFTER: Format = "button";
const ALIGNS: { align: Align; label: string; icon: typeof Bold }[] = [
  { align: "left", label: "Left", icon: AlignLeft },
  { align: "centre", label: "Centre", icon: AlignCenter },
  { align: "right", label: "Right", icon: AlignRight },
  { align: "justify", label: "Justify", icon: AlignJustify },
];
const BUTTONS: { format: Format; label: string; icon: typeof Bold }[] = [
  { format: "bold", label: "Bold", icon: Bold },
  { format: "italic", label: "Italic", icon: Italic },
  { format: "link", label: "Link", icon: Link2 },
  { format: "list", label: "List", icon: List },
  { format: "heading", label: "Heading", icon: Heading },
  { format: "highlight", label: "Highlight box", icon: TextQuote },
  { format: "button", label: "Button", icon: RectangleHorizontal },
  { format: "divider", label: "Divider", icon: Minus },
  { format: "picture", label: "Picture", icon: Image },
  { format: "table", label: "Table", icon: Table },
];

/** A text box with buttons that format what is selected in it, from bold to a highlight box. */
export function FormatTextarea({
  value,
  onValueChange,
  label,
  maxLength,
  ...props
}: Omit<React.TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "onChange"> & {
  value: string;
  onValueChange: (value: string) => void;
  /** The box's own label, which names its group of buttons too. */
  label: string;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  // What to select once the formatted text is in the box.
  const selection = useRef<[number, number] | null>(null);
  useLayoutEffect(() => {
    if (!selection.current || !box.current) return;
    box.current.focus();
    box.current.setSelectionRange(...selection.current);
    selection.current = null;
  }, [value]);

  // Where the selected lines sit, read as the Align menu opens. Null: they do not agree.
  const [alignment, setAlignment] = useState<Align | null>("left");

  const change = (edit: (start: number, end: number) => Edit) => {
    if (!box.current) return;
    const made = edit(box.current.selectionStart, box.current.selectionEnd);
    if (maxLength !== undefined && made.value.length > maxLength) return;
    selection.current = [made.start, made.end];
    onValueChange(made.value);
  };
  const format = (kind: Format) => change((start, end) => applyFormat(kind, value, start, end));

  return (
    <div className="space-y-1">
      <div role="group" aria-label={`Format ${label}`} className="flex flex-wrap gap-1">
        {BUTTONS.map(({ format: kind, label: name, icon: Icon }) => (
          <Fragment key={kind}>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 text-muted-foreground"
              aria-label={name}
              title={name}
              onClick={() => format(kind)}
            >
              <Icon aria-hidden="true" />
            </Button>
            {kind === ALIGN_AFTER && (
              <OverflowMenu
                label="Align"
                icon={ALIGNS.find(({ align }) => align === alignment)?.icon ?? AlignLeft}
                onOpen={() =>
                  box.current && setAlignment(alignmentAt(value, box.current.selectionStart, box.current.selectionEnd))
                }
                items={ALIGNS.map(({ align, label: name, icon }) => ({
                  label: name,
                  icon,
                  checked: align === alignment,
                  onSelect: () => {
                    setAlignment(align);
                    change((start, end) => applyAlign(align, value, start, end));
                  },
                }))}
              />
            )}
          </Fragment>
        ))}
      </div>
      <Textarea
        ref={box}
        value={value}
        maxLength={maxLength}
        onChange={(event) => onValueChange(event.target.value)}
        {...props}
      />
    </div>
  );
}
