import { ChevronRight } from "lucide-react";
import { useState } from "react";

import { TitlePoster } from "@/components/title-poster";
import { badgeVariants } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { coarseHitArea } from "@/lib/hit-area";
import { plural } from "@/lib/format";
import { RATING_LABELS, type RatingSource } from "@/lib/requests/rating-sources";
import { provenanceLabel } from "@/lib/runs/pick-provenance";
import { sentenceCase } from "@/lib/runs/run-stages";
import { titleLinks } from "@/lib/title-links";
import { yearBeside } from "@/lib/title-year";
import type { Pick, RunLibraryBreakdown } from "@/lib/types";
import { cn } from "@/lib/utils";

/** How many titles show before "Show all". */
const FIRST = 10;

type Score = { source: string; value: string };

/** The score to show for a pick and whose it is. A row sorted on another service (IMDb, Trakt) carries that
 *  score too, and it is the one its order follows. 0 means nobody has rated the title. */
function scoreOf(pick: Pick): Score | null {
  if (pick.order_rating != null && pick.order_rating_source) {
    return {
      source: RATING_LABELS[pick.order_rating_source as RatingSource] ?? pick.order_rating_source,
      value: pick.order_rating ? pick.order_rating.toFixed(1) : "Unrated",
    };
  }
  return pick.rating ? { source: "TMDB", value: pick.rating.toFixed(1) } : null;
}

/** One title: its place, artwork, name and why it is there. Its name opens where it came from and where to
 *  look it up. */
function PickLine({ pick, isNew, nameSource }: { pick: Pick; isNew: boolean; nameSource: boolean }) {
  const [open, setOpen] = useState(false);
  const score = scoreOf(pick);
  const links = titleLinks(pick);
  const origin = provenanceLabel(pick);
  const more = links.length > 0 || origin !== "";
  // All one run of text, so a long title wraps with its year.
  const name = (
    <>
      <span className="font-medium underline-offset-4 group-hover/title:underline">{pick.title}</span>
      {yearBeside(pick) && <span className="text-muted-foreground tabular-nums"> ({pick.year})</span>}
      {isNew && (
        <>
          {" "}
          <span className={cn(badgeVariants({ variant: "secondary" }), "ml-1 px-1.5 py-0 text-[11px] font-medium")}>
            New
          </span>
        </>
      )}
    </>
  );
  return (
    <li className="flex items-start gap-3 py-2.5">
      <span className="w-5 shrink-0 text-right text-sm text-faint-foreground tabular-nums">{pick.rank}</span>
      <TitlePoster ratingKey={pick.rating_key} className="sm:h-[60px] sm:w-[40px]" />
      <div className="min-w-0 flex-1 text-sm">
        <div className="flex items-start gap-3">
          {more ? (
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setOpen((value) => !value)}
              className={cn(
                "group/title min-w-0 flex-1 break-words rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                coarseHitArea,
              )}
            >
              {name}
            </button>
          ) : (
            <p className="min-w-0 flex-1 break-words">{name}</p>
          )}
          {score && (
            <span className="shrink-0 text-muted-foreground tabular-nums">
              <span className={nameSource ? undefined : "sr-only"}>{score.source} </span>
              {score.value}
            </span>
          )}
        </div>
        {pick.reason && <p className="mt-0.5 text-[13px] leading-relaxed text-muted-foreground">{pick.reason}</p>}
        {open && (
          <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[13px] text-muted-foreground">
            {origin && <span>{sentenceCase(origin)}</span>}
            {links.map((link) => (
              <a
                key={link.label}
                href={link.href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-foreground underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
              >
                {link.label}
              </a>
            ))}
          </p>
        )}
      </div>
    </li>
  );
}

/** What one library of a row holds after a run, best pick first, with what the run added and took out. */
export function RowPicks({ entry }: { entry: RunLibraryBreakdown }) {
  const [expanded, setExpanded] = useState(false);
  const { added, added_keys: addedKeys, removed, deleted } = entry;
  // By Plex's own id where the run recorded it: two titles can share a name.
  const keys = addedKeys && new Set(addedKeys);
  const titles = new Set(added);
  const isNew = (pick: Pick) => (keys ? keys.has(pick.rating_key) : titles.has(pick.title));

  const picks = [...entry.picks].sort((a, b) => a.rank - b.rank);
  const allNew = picks.length > 0 && picks.every(isNew);
  const sources = new Set(picks.flatMap((pick) => scoreOf(pick)?.source ?? []));
  const oneSource = sources.size === 1 ? [...sources][0] : null;
  const change = entry.created ? ", new row" : allNew ? ", all new" : added.length > 0 ? `, ${added.length} new` : "";

  return (
    <div>
      {picks.length === 0 ? (
        <p className="text-sm text-muted-foreground">No titles in this library.</p>
      ) : (
        <>
          <div className="flex justify-between gap-3 border-b pb-2 text-[13px] text-muted-foreground tabular-nums">
            <span>
              {plural(picks.length, "title")}
              {change}
            </span>
            {oneSource && <span>{oneSource} score</span>}
          </div>
          <ol className="divide-y divide-border/50">
            {(expanded ? picks : picks.slice(0, FIRST)).map((pick) => (
              <PickLine
                key={pick.rank}
                pick={pick}
                isNew={!allNew && isNew(pick)}
                nameSource={oneSource === null}
              />
            ))}
          </ol>
        </>
      )}
      {picks.length > FIRST && (
        <Button variant="outline" size="sm" className="mt-3" onClick={() => setExpanded((value) => !value)}>
          {expanded ? "Show fewer" : `Show all ${picks.length}`}
        </Button>
      )}
      {removed.length > 0 && (
        <details className="group/removed mt-4 text-[13px] text-muted-foreground">
          <summary
            className={cn(
              "inline-flex cursor-pointer list-none items-center gap-1 rounded-sm hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden",
              coarseHitArea,
            )}
          >
            <ChevronRight
              aria-hidden="true"
              className="size-3.5 transition-transform group-open/removed:rotate-90 motion-reduce:transition-none"
            />
            {plural(removed.length, "title")} removed
          </summary>
          <p className="mt-1 max-w-prose pl-[1.125rem] leading-relaxed">{removed.join(", ")}</p>
        </details>
      )}
      {deleted.length > 0 && (
        <p className="mt-4 text-[13px] text-muted-foreground">
          {deleted.length === 1
            ? "Row deleted, because this person no longer gets it"
            : "Rows deleted, because this person no longer gets them"}
          : {deleted.join(", ")}
        </p>
      )}
    </div>
  );
}
