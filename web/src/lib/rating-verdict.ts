import type { WatchedPage } from "@/lib/types";

/** The page-level facts that decide whether a rating is acting on anything. */
export type RatingContext = Pick<WatchedPage, "dislike_threshold" | "ratings_trusted">;

export type RatingVerdict = {
  /** Their rating on Plex's five-star scale — 2/10 reads as 1. */
  stars: number;
  /** This rating is why the title stopped seeding their rows. */
  blocked: boolean;
  /** The rating is displayed but deliberately not acted on, and this says why. */
  ignoredReason: "tool-written" | "distrusted-account" | "switched-off" | null;
};

/** Plex writes whole numbers only, so a fraction means a tool wrote it — see `is_human_rating`
 *  in the backend, which this deliberately mirrors. Kept identical on both sides so the page never
 *  claims a rating is acting when the run ignored it. */
function isHumanRating(rating: number): boolean {
  return Number.isInteger(rating);
}

/** How one person's rating of one title should read, or null if they never rated it.
 *
 *  Every branch here is a claim the UI makes about why a row is or isn't shaping someone's picks.
 */
export function ratingVerdict(
  rating: number | null | undefined,
  page: RatingContext,
): RatingVerdict | null {
  if (rating == null) return null;
  const stars = rating / 2;
  if (!isHumanRating(rating))
    return { stars, blocked: false, ignoredReason: "tool-written" };
  if (!page.ratings_trusted)
    return { stars, blocked: false, ignoredReason: "distrusted-account" };
  if (page.dislike_threshold === null)
    return { stars, blocked: false, ignoredReason: "switched-off" };
  return {
    stars,
    blocked: rating <= page.dislike_threshold,
    ignoredReason: null,
  };
}
