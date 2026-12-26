import type { HTMLAttributes, ReactNode } from "react";
import { scrollStrip, useScrollStrip } from "@/lib/hooks/use-scroll-strip";
import { cn } from "@/lib/utils";

/** A single keyboard stop for related views. `id` also connects the active TabPanel. */
export function Tabs<T extends string>({ id, value, onChange, options, ariaLabel, className }: {
  id: string;
  value: T;
  onChange: (value: T) => void;
  options: readonly {
    value: T;
    label: ReactNode;
    /** The accessible name, where the label and count read badly run together. */
    ariaLabel?: string;
    title?: string;
    /** A pill after the label. Nothing is drawn when undefined. */
    count?: ReactNode;
  }[];
  ariaLabel: string;
  className?: string;
}) {
  const [ref, style] = useScrollStrip<HTMLDivElement>();
  return <div ref={ref} style={style} role="tablist" aria-label={ariaLabel} className={cn("relative flex max-w-full gap-1 overflow-x-auto border-b", scrollStrip, className)}>
    {options.map((option, index) => <button
      key={option.value}
      type="button"
      role="tab"
      id={`${id}-tab-${option.value}`}
      aria-label={option.ariaLabel}
      title={option.title}
      aria-controls={`${id}-panel-${option.value}`}
      aria-selected={value === option.value}
      tabIndex={value === option.value ? 0 : -1}
      className={cn("inline-flex shrink-0 items-center gap-2 border-b-2 px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring", value === option.value ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}
      onClick={() => onChange(option.value)}
      onKeyDown={(event) => {
        const offset = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
        if (!offset && event.key !== "Home" && event.key !== "End") return;
        event.preventDefault();
        const target = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1 : (index + offset + options.length) % options.length;
        const next = options[target];
        if (!next) return;
        onChange(next.value);
        event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[target]?.focus();
      }}
    >
      {option.label}
      {option.count !== undefined && <span className={cn("rounded-full px-1.5 py-0.5 text-xs tabular-nums", value === option.value ? "bg-raised text-foreground" : "bg-muted text-muted-foreground")}>{option.count}</span>}
    </button>)}
  </div>;
}

export function TabPanel({ id, value, className, ...props }: HTMLAttributes<HTMLDivElement> & { id: string; value: string }) {
  return <div {...props} id={`${id}-panel-${value}`} role="tabpanel" aria-labelledby={`${id}-tab-${value}`} tabIndex={0} className={cn("focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", className)} />;
}
