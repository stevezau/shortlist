import { Fragment } from "react";

import { NAME_SOURCE_LABELS } from "@/lib/people/name-sources";
import { selectedClass, unselectedClass } from "@/lib/selected";
import { cn } from "@/lib/utils";

/** The sources of one name, in the order they are tried. `source` is the one in use, when there is a person. */
export function NameOrder({ order, source }: { order: readonly string[]; source?: string }) {
  return (
    <span className="flex flex-wrap items-center gap-1 text-xs">
      {order.map((entry, index) => (
        <Fragment key={entry}>
          {index > 0 && (
            <span aria-hidden="true" className="text-muted-foreground">
              →
            </span>
          )}
          <span
            className={cn(
              "rounded-full border px-2 py-0.5",
              entry === source ? cn(selectedClass, "font-semibold") : unselectedClass,
            )}
          >
            {NAME_SOURCE_LABELS[entry] ?? entry}
            {entry === source && <span className="sr-only"> (in use)</span>}
          </span>
        </Fragment>
      ))}
    </span>
  );
}
