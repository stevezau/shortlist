import { useId, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { scrollStrip, useScrollStrip } from "@/lib/hooks/use-scroll-strip";
import { selectedClass, unselectedClass } from "@/lib/selected";
import { cn } from "@/lib/utils";

/** A group of buttons has no name of its own, so it takes one of the three. */
type SegmentedName =
  /** Visible caption; when set, the buttons are wrapped in a labelled fieldset. */
  | { legend: string; ariaLabel?: undefined; ariaLabelledBy?: undefined }
  /** Screen-reader label when there is no visible legend. */
  | { ariaLabel: string; legend?: undefined; ariaLabelledBy?: undefined }
  /** The id of a visible caption that names the group, where text sits between it and the buttons. */
  | { ariaLabelledBy: string; legend?: undefined; ariaLabel?: undefined };

/**
 * A single-select segmented control — a row of chip buttons where exactly one is active. Used for
 * every "pick one" choice in the app (cadence, row size, media, tone, built-how) so they all look
 * and behave identically. Pass `legend` to wrap the group in a `<fieldset>` with an accessible
 * caption, or `ariaLabel` when the control already sits under its own label.
 */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  legend,
  ariaLabel,
  ariaLabelledBy,
  joined = false,
}: SegmentedName & {
  /** `null` when nothing is selected yet. */
  value: T | null;
  options: {
    value: T;
    label: ReactNode;
    disabled?: boolean;
    reason?: string;
  }[];
  onChange: (value: T) => void;
  /** One bordered bar with hairlines between the options, rather than a row of separate chips — for
   *  a filter or a window that sits in a header row beside other controls. */
  joined?: boolean;
}) {
  const [stripRef, stripStyle] = useScrollStrip<HTMLDivElement>();
  const id = useId();
  // The same pattern as `GatedSwitch`: a natively disabled button takes no focus and no hover, so an
  // option with a reason is `aria-disabled` instead and its reason is read out as its description.
  const gate = (option: (typeof options)[number], index: number) => {
    const reason = option.disabled ? option.reason : undefined;
    return {
      "aria-pressed": value === option.value,
      disabled: option.disabled && !reason,
      "aria-disabled": reason ? true : undefined,
      "aria-describedby": reason ? `${id}-${index}` : undefined,
      title: reason,
      onClick: reason ? undefined : () => onChange(option.value),
    };
  };
  const buttons = joined ? (
    // Scrolls inside itself rather than wrapping: a joined bar broken over two lines reads as two
    // controls, and at 320px it must never push the page sideways. The focus ring is inset because
    // the scroller clips anything drawn outside it.
    <div
      ref={stripRef}
      style={stripStyle}
      className={cn("relative inline-flex max-w-full divide-x divide-border overflow-x-auto rounded-lg border border-border-strong bg-elevated", scrollStrip)}
    >
      {options.map((option, index) => (
        <button
          key={option.value}
          type="button"
          {...gate(option, index)}
          className={cn(
            "inline-flex h-8 shrink-0 items-center whitespace-nowrap px-2 text-[13px] sm:px-3 font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 aria-disabled:cursor-not-allowed aria-disabled:opacity-50 motion-reduce:transition-none",
            value === option.value ? selectedClass : "text-muted-foreground hover:bg-raised hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  ) : (
    <div className="flex flex-wrap gap-2">
      {options.map((option, index) => (
        <Button
          key={option.value}
          size="sm"
          variant="outline"
          type="button"
          {...gate(option, index)}
          className={cn(
            "aria-disabled:cursor-not-allowed aria-disabled:opacity-50",
            value === option.value ? selectedClass : unselectedClass,
          )}
        >
          {option.label}
        </Button>
      ))}
    </div>
  );
  // Beside the bar, not inside it: in a button the reason would join its name.
  const reasons = options.map((option, index) =>
    option.disabled && option.reason ? (
      <span key={option.value} id={`${id}-${index}`} className="sr-only">
        {option.reason}
      </span>
    ) : null,
  );

  if (legend) {
    return (
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{legend}</legend>
        {buttons}
        {reasons}
      </fieldset>
    );
  }
  return (
    // `min-w-0` lets a joined bar inside a flex row shrink to the row and scroll, rather than
    // holding the row open at its full width (a flex item's minimum is its content's, 384px at 320).
    <div role="group" aria-label={ariaLabel} aria-labelledby={ariaLabelledBy} className={joined ? "min-w-0 max-w-full" : undefined}>
      {buttons}
      {reasons}
    </div>
  );
}
