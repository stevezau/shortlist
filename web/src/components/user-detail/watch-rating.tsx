import { Star } from "lucide-react";

import { ratingVerdict, type RatingContext, type RatingVerdict } from "@/lib/requests/rating-verdict";

const IGNORED_TITLE: Record<
  NonNullable<RatingVerdict["ignoredReason"]>,
  string
> = {
  "tool-written":
    "Not set by the person (another tool wrote it), so it is ignored.",
  "distrusted-account":
    "Another tool writes ratings on this account, so Shortlist ignores all of them.",
  "switched-off":
    "Plex ratings are off in Settings, so this is ignored.",
};

/** What someone rated a title, shown beside the watch it belongs to.
 *
 *  Renders nothing at all for the ~99.7% of watches nobody rated, rather than an empty placeholder:
 *  a column of blanks would imply the list is mostly missing data when it is mostly just unrated.
 */
export function WatchRating({
  rating,
  page,
}: {
  rating: number | null | undefined;
  page: RatingContext;
}) {
  const verdict = ratingVerdict(rating, page);
  if (!verdict) return null;

  const label = `${verdict.stars} out of 5`;
  if (verdict.blocked) {
    return (
      <span
        className="inline-flex items-center gap-1 text-destructive-text"
        title="Rated low in Plex, so it is not used to find similar titles."
      >
        <Star className="h-3 w-3 fill-current" aria-hidden />
        {verdict.stars} · not used
        <span className="sr-only">
          Rated {label}, so it no longer shapes their picks
        </span>
      </span>
    );
  }
  return (
    <span
      className={
        verdict.ignoredReason
          ? "inline-flex items-center gap-1 text-muted-foreground/60"
          : "inline-flex items-center gap-1 text-primary"
      }
      title={
        verdict.ignoredReason
          ? IGNORED_TITLE[verdict.ignoredReason]
          : `They rated this ${label} in Plex`
      }
    >
      <Star className="h-3 w-3 fill-current" aria-hidden />
      {verdict.stars}
      <span className="sr-only">Rated {label}</span>
    </span>
  );
}
