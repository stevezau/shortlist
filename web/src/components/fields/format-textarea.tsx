import { useLayoutEffect, useRef } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { applyFormat, type Format } from "@/lib/format-text";
import { cn } from "@/lib/utils";

const BUTTONS: { format: Format; name: string; text: string; className?: string }[] = [
  { format: "bold", name: "Bold", text: "B", className: "font-bold" },
  { format: "italic", name: "Italic", text: "I", className: "italic" },
  { format: "link", name: "Link", text: "Link" },
  { format: "list", name: "List", text: "List" },
  { format: "heading", name: "Heading", text: "Heading" },
  { format: "button", name: "Button", text: "Button" },
];

/** A text box with buttons that format what is selected in it. */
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

  const format = (kind: Format) => {
    if (!box.current) return;
    const made = applyFormat(kind, value, box.current.selectionStart, box.current.selectionEnd);
    if (maxLength !== undefined && made.value.length > maxLength) return;
    selection.current = [made.start, made.end];
    onValueChange(made.value);
  };

  return (
    <div className="space-y-1">
      <div role="group" aria-label={`Format ${label}`} className="flex flex-wrap gap-0.5">
        {BUTTONS.map(({ format: kind, name, text, className }) => (
          <Button
            key={kind}
            type="button"
            variant="ghost"
            size="sm"
            className={cn("min-w-8 px-2 text-muted-foreground", className)}
            aria-label={name}
            onClick={() => format(kind)}
          >
            {text}
          </Button>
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
