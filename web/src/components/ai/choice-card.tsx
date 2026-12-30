import { useId, type ReactNode } from "react";

import { cn } from "@/lib/utils";

/** One radio choice with room under it for what choosing it asks for. */
export function ChoiceCard({
  title,
  description,
  tag,
  checked,
  onChoose,
  name = "ai-choice",
  children,
}: {
  title: string;
  description: string;
  tag?: ReactNode;
  checked: boolean;
  onChoose: () => void;
  /** The radio group's name, shared by the cards of one choice. */
  name?: string;
  children?: ReactNode;
}) {
  const id = useId();
  return (
    <div className={cn("rounded-lg border bg-card p-4", checked && "border-primary")}>
      <label className="flex cursor-pointer items-start gap-3">
        <input
          type="radio"
          name={name}
          className="mt-1 size-4 shrink-0 accent-foreground"
          checked={checked}
          onChange={onChoose}
          aria-labelledby={`${id}-title`}
          aria-describedby={`${id}-description`}
        />
        <span className="min-w-0 space-y-1">
          <span className="flex flex-wrap items-center gap-2">
            <span id={`${id}-title`} className="font-medium">
              {title}
            </span>
            {tag}
          </span>
          <span id={`${id}-description`} className="block text-sm text-muted-foreground">
            {description}
          </span>
        </span>
      </label>
      {children && <div className="mt-3 space-y-3 sm:pl-7">{children}</div>}
    </div>
  );
}
