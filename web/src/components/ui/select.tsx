import * as React from "react";

import { cn } from "@/lib/utils";

/** The look of every native `<select>`. Full width by default: a native select sizes itself to its
 *  widest option, which would push a narrow dialog sideways. */
export const SELECT_CLASS =
  "h-9 w-full max-w-full rounded-md border border-input bg-elevated px-3 text-sm shadow-sm " +
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60";

/**
 * A native select. `compact` is the small inline one, as wide as its options. A width or height in
 * `className` replaces the default (tailwind-merge), where appending it to a class string would not.
 */
export function Select({ className, compact = false, ...props }: React.ComponentProps<"select"> & { compact?: boolean }) {
  return <select className={cn(SELECT_CLASS, compact && "h-8 w-auto max-w-none px-2 text-xs", className)} {...props} />;
}
