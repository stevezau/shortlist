import { useState } from "react";

import { TitlePoster } from "@/components/title-poster";
import { coarseHitArea } from "@/lib/hit-area";
import { pickExplanation } from "@/lib/runs/pick-provenance";
import type { Pick } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * A person's picks as one poster grid in rank order, the reason for each under its own
 * poster. Grouping by reason was tried: with a distinct seed per pick, every group held one or two
 * posters and the tab read as a tall sparse run log. Ranks stay on the poster corner.
 *
 * `collapseAfter` caps the posters shown at first; a collapsed pick is not in the DOM, so its artwork
 * is not fetched until the list is expanded.
 */
export function GroupedPicks({ picks, collapseAfter }: { picks: Pick[]; collapseAfter: number }) {
  const [expanded, setExpanded] = useState(false);
  const ordered = [...picks].sort((a, b) => a.rank - b.rank);
  const collapses = ordered.length > collapseAfter;
  const shown = collapses && !expanded ? ordered.slice(0, collapseAfter) : ordered;

  return (
    <div>
      <ul className="grid grid-cols-3 gap-3 sm:grid-cols-[repeat(auto-fill,minmax(7.5rem,1fr))] sm:gap-4">
        {shown.map((pick) => {
          const { reason, provenance } = pickExplanation(pick);
          // Where it came from stands in only when there is no reason; both are in the tooltip.
          const why = reason || provenance;
          return (
            <li key={pick.rank} className="min-w-0">
              <div className="relative">
                <TitlePoster ratingKey={pick.rating_key} className="h-auto w-full aspect-[2/3] sm:h-auto sm:w-full" />
                <span className="absolute left-1 top-1 rounded bg-background/80 px-1.5 text-xs font-medium tabular-nums text-muted-foreground">
                  {pick.rank}
                </span>
              </div>
              <div className="mt-1.5 truncate text-sm font-medium" title={pick.title}>
                {pick.title}
              </div>
              {why && (
                <div
                  className="line-clamp-2 text-xs text-muted-foreground"
                  title={[reason, provenance].filter(Boolean).join(", ")}
                >
                  {why}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {collapses && (
        <div className="pt-4">
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className={cn("text-sm font-medium text-muted-foreground hover:text-foreground focus-visible:underline focus-visible:outline-none", coarseHitArea)}
            aria-expanded={expanded}
          >
            {expanded ? "Show fewer" : `Show all ${ordered.length} titles`}
          </button>
        </div>
      )}
    </div>
  );
}
