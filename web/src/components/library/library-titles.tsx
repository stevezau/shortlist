import { useId, type ReactNode } from "react";

import { TitlePoster } from "@/components/title-poster";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { withYear } from "@/lib/library-titles";
import type { LibraryMatch } from "@/lib/types";

/** "95 min, Rated PG-13, IMDb 8.3, Rotten Tomatoes 87% critics, 92% audience", with only what is known. */
function facts(title: LibraryMatch): string {
  const percent = (value: number) => `${Math.round(value * 10)}%`;
  const rotten = [
    title.rt_critic !== null && `${percent(title.rt_critic)} critics`,
    title.rt_audience !== null && `${percent(title.rt_audience)} audience`,
  ].filter(Boolean);
  return [
    title.minutes && `${title.minutes} min${title.media === "show" ? " per episode" : ""}`,
    title.content_rating && `Rated ${title.content_rating}`,
    title.imdb !== null && `IMDb ${title.imdb.toFixed(1)}`,
    rotten.length > 0 && `Rotten Tomatoes ${rotten.join(", ")}`,
  ]
    .filter(Boolean)
    .join(", ");
}

/** Where the titles will be, while they are looked for. */
export function TitlesLoading() {
  return (
    <div role="status" aria-label="Searching" className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
      {[0, 1, 2, 3].map((n) => (
        <Skeleton key={n} className="h-36 w-full" />
      ))}
    </div>
  );
}

/** Titles as cards, each a way on to the ones like it. */
export function Titles({
  heading,
  action,
  titles,
  onMoreLike,
  children,
}: {
  /** Null where the list already has a heading above it. */
  heading: string | null;
  /** A button beside the heading. */
  action?: ReactNode;
  titles: LibraryMatch[];
  onMoreLike: (title: LibraryMatch) => void;
  children?: ReactNode;
}) {
  const id = useId();
  return (
    <section className="space-y-3" aria-labelledby={heading ? `${id}-heading` : undefined}>
      {(heading || action) && (
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 sm:text-right">
          {heading && (
            <h2 id={`${id}-heading`} className="min-w-0 text-left text-lg font-semibold [overflow-wrap:anywhere]">
              {heading}
            </h2>
          )}
          {action && <div className="sm:ml-auto">{action}</div>}
        </div>
      )}
      {children}
      <ul className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
        {titles.map((title) => {
          const nameId = `${id}-${title.media}-${title.tmdb_id}`;
          return (
            <li key={nameId} className="flex min-w-0 gap-3 rounded-xl border bg-card p-3 shadow-elevated">
              <TitlePoster ratingKey={title.rating_key} />
              <div className="flex min-w-0 flex-1 flex-col items-start gap-1 [overflow-wrap:anywhere]">
                <p id={nameId} className="font-medium leading-snug">
                  {withYear(title)}
                </p>
                {title.genres.length > 0 && (
                  <p className="text-xs text-muted-foreground">{title.genres.join(", ")}</p>
                )}
                {facts(title) && <p className="text-xs">{facts(title)}</p>}
                <p className="line-clamp-2 text-sm text-muted-foreground">{title.summary}</p>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="-ml-3 mt-auto"
                  aria-describedby={nameId}
                  onClick={() => onMoreLike(title)}
                >
                  More like this
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
