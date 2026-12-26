import type { WatchedTitle } from "@/lib/types";

/** How much of a show they've actually seen, or how often they've rewatched a film.
 *
 *  This is the line that answers "I've watched that — why was it recommended?". A part-watched show
 *  is CORRECTLY still eligible (the engine only drops one it counts as finished), and until
 *  the page said so the only way to find that out was to ask. Both counts are null for movies and
 *  for anything Plex reports no episode totals for — "0 of 0" would be a different, wrong claim.
 */
export function watchDepth(item: WatchedTitle): string | null {
  if (item.media_type === "show") {
    if (item.leaf_count == null || item.viewed_leaf_count == null) return null;
    if (item.viewed_leaf_count >= item.leaf_count) return "Finished";
    // Listed with no episode watched: Plex records the show as played, but the watched episodes
    // are no longer in the library (#173). "0 of N" would claim the opposite.
    if (item.viewed_leaf_count === 0) return "watched before";
    return `${item.viewed_leaf_count} of ${item.leaf_count} episodes`;
  }
  return item.watch_count > 1 ? `watched ${item.watch_count}×` : null;
}
