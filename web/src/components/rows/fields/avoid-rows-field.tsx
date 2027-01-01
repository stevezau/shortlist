import type { ReactNode } from "react";

import { QueryBoundary } from "@/components/query-boundary";
import { RowName } from "@/components/rows/row-name";
import { Skeleton } from "@/components/ui/skeleton";
import { usesTheme } from "@/lib/placeholders";
import { useCollections } from "@/lib/queries";
import { themedName } from "@/lib/rows/collections";
import type { Collection } from "@/lib/types";

/** An AI row is named from its theme (`{theme_emoji} {theme}`). Where each person has their own, the slug tells
 *  the rows apart. */
function friendlyName(row: Collection): ReactNode {
  if (usesTheme(row.name) && !row.theme_name) return `AI row (${row.slug})`;
  return <RowName name={themedName(row, row.name)} className="font-normal" />;
}

/** Which of each person's other rows this one leaves out. */
export function AvoidRows({
  ownSlug,
  chosen,
  onChange,
}: {
  ownSlug: string | null;
  chosen: string[];
  onChange: (rows: string[] | null) => void;
}) {
  const rows = useCollections();
  const toggle = (slug: string) => {
    const next = chosen.includes(slug) ? chosen.filter((s) => s !== slug) : [...chosen, slug];
    onChange(next.length === 0 ? null : next);
  };
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">Keep out titles already in:</legend>
      <QueryBoundary
        query={rows}
        errorMessage="Couldn’t read your other rows."
        skeleton={
          <div role="status" aria-label="Checking the other rows" className="space-y-2">
            <Skeleton className="h-5 w-1/2" />
            <Skeleton className="h-5 w-1/3" />
          </div>
        }
        isEmpty={(all) => !all.some((row) => row.build === "per_person" && row.slug !== ownSlug)}
        empty={<p className="text-sm text-muted-foreground">No other rows to compare with.</p>}
      >
        {(all) => (
          <>
            <ul className="space-y-1">
              {all
                .filter((row) => row.build === "per_person" && row.slug !== ownSlug)
                .map((row) => (
                  <li key={row.slug}>
                    <label className="flex cursor-pointer items-start gap-2.5 rounded-md px-2 py-1.5 text-sm hover:bg-muted/50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                      <input
                        type="checkbox"
                        checked={chosen.includes(row.slug)}
                        onChange={() => toggle(row.slug)}
                        className="mt-0.5 h-4 w-4 shrink-0 accent-primary focus-visible:outline-none"
                      />
                      {friendlyName(row)}
                    </label>
                  </li>
                ))}
            </ul>
            <p className="text-sm text-muted-foreground">
              Titles in these rows are left out of this one. Rows build in order, so a later row keeps out what an earlier one picked.
            </p>
          </>
        )}
      </QueryBoundary>
    </fieldset>
  );
}
