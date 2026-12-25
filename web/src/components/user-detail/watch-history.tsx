import { Ban, Search } from "lucide-react";
import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { Segmented } from "@/components/segmented";
import { TitlePoster } from "@/components/title-poster";
import { WatchRating } from "@/components/user-detail/watch-rating";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { timeAgo } from "@/lib/format";
import { useBlockSeed, useUserWatched } from "@/lib/queries";
import { blockedSeeds } from "@/lib/types";
import type { User, WatchedPage, WatchedTitle } from "@/lib/types";
import { useDebouncedValue } from "@/lib/use-debounced-value";
import { libraryOptions } from "@/lib/watched-libraries";

const PAGE = 25;

/** How much of a show they've actually seen, or how often they've rewatched a film.
 *
 *  This is the line that answers "I've watched that — why was it recommended?". A part-watched show
 *  is CORRECTLY still eligible (the engine only drops one seen past `watched_show_pct`), and until
 *  the page said so the only way to find that out was to ask. Both counts are null for movies and
 *  for anything Plex reports no episode totals for — "0 of 0" would be a different, wrong claim.
 */
export function watchDepth(item: WatchedTitle): string | null {
  if (item.media_type === "show") {
    if (item.leaf_count == null || item.viewed_leaf_count == null) return null;
    if (item.viewed_leaf_count >= item.leaf_count) return "finished";
    // Listed with no episode watched: Plex records the show as played, but the watched episodes
    // are no longer in the library (#173). "0 of N" would claim the opposite.
    if (item.viewed_leaf_count === 0) return "watched before";
    return `${item.viewed_leaf_count} of ${item.leaf_count} episodes`;
  }
  return item.watch_count > 1 ? `watched ${item.watch_count}×` : null;
}

/** Why an active filter found nothing, in the words of the filters that are on.
 *
 *  The combination worth naming is a type and a library that can't both be true — a TV library holds
 *  no movies — which otherwise looks like a broken page rather than an impossible question.
 */
function emptyFilterHint(mediaType: string, library: string): string {
  const type = mediaType === "movie" ? "movies" : "shows";
  if (mediaType && library) return `No ${type} watched in ${library}.`;
  if (library) return `Nothing watched in ${library} yet.`;
  return "No watched title of that type yet.";
}

/** A user's watched set, searchable — read from Shortlist's cache rather than live from Plex.
 *
 *  That choice is the point: this is the SAME set every recommendation is filtered against, so the
 *  page can answer why something was picked. The cost is freshness, which the footer states rather
 *  than hides — a live read would be fresher but could only ever show the 25 most recent titles,
 *  making a search box that mostly finds nothing.
 *
 *  Each watch carries a Block control, because THIS is where you realise a watch shouldn't be shaping
 *  their picks — you're looking at the sport, or the thing they put on for a friend. Sending someone
 *  to a separate settings panel to retype a title that's already on screen is the kind of small
 *  friction that means the feature never gets used.
 */
export function WatchHistory({
  userId,
  user,
}: {
  userId: number;
  user?: User;
}) {
  const [search, setSearch] = useState("");
  const [mediaType, setMediaType] = useState<"" | "movie" | "show">("");
  const [library, setLibrary] = useState("");
  const [limit, setLimit] = useState(PAGE);
  const debounced = useDebouncedValue(search, 250);
  const query = useUserWatched(userId, {
    q: debounced,
    mediaType,
    library,
    limit,
  });
  const block = useBlockSeed(userId);
  const alreadyBlocked = new Set(
    blockedSeeds(user?.prefs).map((seed) => seed.tmdb_id),
  );

  // A new filter starts a new list — carrying the old "Show 50 more" over would ask the server for
  // 200 rows of a search that has three.
  const reset = (next: () => void) => {
    setLimit(PAGE);
    next();
  };

  // Read off the last page rather than a second request: the response carries every library this
  // person has watched in, unnarrowed by the current filter.
  const libraries = libraryOptions(
    query.data?.libraries ?? [],
    mediaType,
    library,
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="relative sm:max-w-xs sm:flex-1">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            type="search"
            className="pl-9"
            placeholder="Search watched titles…"
            aria-label="Search watched titles"
            value={search}
            onChange={(e) => reset(() => setSearch(e.target.value))}
          />
        </div>
        {/* Wraps rather than overflows: a phone at 320px cannot hold the type buttons and the
            library dropdown on one line, and a toolbar that scrolls sideways is worse than one that
            takes two rows. */}
        <div className="flex flex-wrap items-center gap-2">
          <Segmented<"" | "movie" | "show">
            value={mediaType}
            ariaLabel="Filter by type"
            options={[
              { value: "", label: "All" },
              { value: "movie", label: "Movies" },
              { value: "show", label: "Shows" },
            ]}
            onChange={(value) => reset(() => setMediaType(value))}
          />
          {/* A dropdown rather than more buttons: library counts vary from two to a dozen between
              servers, and a segmented row of a dozen wrecks the toolbar. Absent entirely on a server
              where it would only repeat the Movies/Shows buttons — see `libraryOptions`. */}
          {libraries.length > 1 && (
            <Select
              value={library}
              onChange={(e) => reset(() => setLibrary(e.target.value))}
              aria-label="Filter by library"
              /* A native select sizes itself to its WIDEST option, and a Plex library can be called
                 anything — "4K HDR Remux Collection — Director's Cuts and Extended Editions"
                 measured 470px, which ran 212px off a 320px phone. Capped and truncated instead;
                 the open dropdown is drawn by the browser outside the page box, so full names stay
                 readable while choosing. `min-w-0` is what lets it shrink inside the flex row. */
              className="w-auto min-w-0 max-w-[11rem] truncate px-2"
            >
              <option value="">All libraries</option>
              {libraries.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </Select>
          )}
        </div>
      </div>

      <QueryBoundary
        query={query}
        skeleton={<Skeleton className="h-40 w-full" />}
        isEmpty={(page) => page.items.length === 0}
        empty={
          debounced || mediaType || library ? (
            <EmptyState
              title="Nothing matches that"
              hint={
                debounced
                  ? `No watched title contains “${debounced}”. Their history may not have synced yet. Check the count below the list.`
                  : emptyFilterHint(mediaType, library)
              }
            />
          ) : (
            <EmptyState
              title="No watch history"
              hint="Nothing watched yet. Recommendations start once they watch something."
            />
          )
        }
      >
        {(page) => (
          <>
            <ul className="divide-y">
              {page.items.map((item) => {
                const depth = watchDepth(item);
                return (
                  <li
                    // A watch has no id of its own; this tuple is unique per watch event, unlike
                    // an array index, which reuses DOM across titles when the page reorders.
                    key={`${item.watched_at}|${item.media_type}|${item.tmdb_id}|${item.title}|${item.season}|${item.episode}`}
                    className="flex flex-wrap items-center gap-3 py-2"
                  >
                    {/* The artwork is how you recognise a title you only half-remember watching,
                        which is the question this list exists to answer. Smaller than the 58x87 the
                        pick lists use: this page shows 25 rows at once, and a full-size tile turns
                        that into three screens of scrolling for the same information.

                        `items-center` rather than the baseline this row used before — with a tile in
                        it there is no shared baseline to align to, and the meta column would hang off
                        the top of the poster. */}
                    <TitlePoster
                      ratingKey={item.rating_key}
                      className="h-[45px] w-[30px] sm:h-[54px] sm:w-[36px]"
                    />
                    {/* Title over meta below `sm`, side by side above it. The meta column cannot
                        shrink — it holds a Block button — so on a 320px screen the poster's 42px
                        pushed it 2px past the viewport (measured) and the whole page scrolled
                        sideways. Stacking is what buys those pixels back without shrinking the
                        artwork to something you cannot recognise a film by. */}
                    <div className="flex min-w-0 flex-1 flex-col gap-1 sm:flex-row sm:items-center sm:justify-between sm:gap-3">
                      <span className="min-w-0 text-sm">
                        <span className="font-medium">{item.title}</span>
                        {item.year ? (
                          <span className="text-muted-foreground">
                            {" "}
                            ({item.year})
                          </span>
                        ) : null}
                        {/* Which Plex libraries hold it — on EVERY row, not only where it
                            disambiguates. Two tags is a title stored twice: this row used to be two
                            rows, each with its own Block button that did the same thing. Absent only
                            for a watch cached before the name was recorded; the next sync fills that
                            in, and no tag is better than a guessed one.

                            `flex-wrap` because a title can sit in many libraries (nine, on a server
                            built to test it) and the tags must wrap inside the row rather than push
                            the page sideways. */}
                        {/* `align-middle`, not a length: the tag is bigger than the text beside it, so
                            aligning their BASELINES leaves it floating ~5px high (measured). Centring
                            the box lands within 1.5px of the title's optical centre and stays right if
                            the tag's padding or font size ever change — a tuned `align-[-0.4em]` hits
                            0.3px today and drifts the moment either does. */}
                        {item.libraries.map((name) => (
                          <span
                            key={name}
                            className="ml-1.5 inline-block max-w-full truncate rounded border border-border bg-elevated px-1.5 py-px align-middle text-[0.7rem] leading-4 text-muted-foreground"
                            title={name}
                          >
                            {name}
                          </span>
                        ))}
                      </span>
                      <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground sm:shrink-0">
                        {item.media_type === "show" ? "Show" : "Movie"}
                        {depth ? ` · ${depth}` : ""} · {timeAgo(item.watched_at)}
                        <WatchRating rating={item.user_rating} page={page} />
                        {/* No tmdb:// GUID means nothing a block could key on, so no button rather than one
                            that fails. */}
                        {item.tmdb_id !== null &&
                          (alreadyBlocked.has(item.tmdb_id) ? (
                            <span
                              className="inline-flex items-center gap-1 text-muted-foreground/70"
                              title="Blocked: kept in their history, not used for picks"
                            >
                              <Ban className="h-3 w-3" aria-hidden />
                              blocked
                            </span>
                          ) : (
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-6 px-1.5 text-xs text-muted-foreground hover:text-foreground"
                              disabled={block.isPending}
                              title={`Stop using "${item.title}" for their picks`}
                              aria-label={`Block ${item.title}`}
                              onClick={() =>
                                block.mutate({
                                  tmdbId: item.tmdb_id as number,
                                  title: item.title,
                                  mediaType: item.media_type,
                                  year: item.year ?? undefined,
                                })
                              }
                            >
                              <Ban className="h-3 w-3" aria-hidden />
                              Block
                            </Button>
                          ))}
                      </span>
                    </div>
                    {/* Under the row that was clicked: the list is long, and one mutation serves it all. */}
                    {block.isError &&
                      block.variables.tmdbId === item.tmdb_id &&
                      block.variables.mediaType === item.media_type && (
                        <MutationAlert
                          className="basis-full"
                          error={block.error}
                          lead={`“${block.variables.title}” isn’t blocked.`}
                          fallback="Couldn’t block that title. Try again."
                          onRetry={() => block.mutate(block.variables)}
                        />
                      )}
                  </li>
                );
              })}
            </ul>

            {page.total > page.items.length && (
              <div className="flex justify-center">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setLimit((n) => n + 50)}
                >
                  Show 50 more
                </Button>
              </div>
            )}

            <SyncFooter page={page} shown={page.items.length} />
          </>
        )}
      </QueryBoundary>
    </div>
  );
}

/** What this list is and how complete it is. Without it "I watched that and it still got picked"
 *  has no visible answer — the set may simply not have been read yet. */
function SyncFooter({ page, shown }: { page: WatchedPage; shown: number }) {
  return (
    <div className="space-y-1.5 border-t pt-3 text-xs text-muted-foreground">
      <p>
        Showing {shown} of {page.total} titles
        {" "}
        ·{" "}
        {page.last_full_sync_at ? (
          <>last full sync {timeAgo(page.last_full_sync_at)}</>
        ) : (
          <>
            never fully synced. Run{" "}
            <strong className="text-foreground">Sync watch history</strong> in
            Jobs
          </>
        )}
      </p>
      <RatingsNote page={page} />
    </div>
  );
}

/** Why the ratings in this list are, or aren't, changing anything.
 *
 *  The distrusted case is the one that has to be said out loud: an account whose ratings were
 *  written by another tool shows a full column of stars that affect nothing, and silence there reads
 *  as a broken feature rather than a deliberate refusal. Says nothing at all when nobody has rated
 *  anything, which is most people — an explanation of an absent feature is just noise.
 */
function RatingsNote({ page }: { page: WatchedPage }) {
  if (!page.rated_count) return null;
  if (!page.ratings_trusted) {
    return (
      <p role="status" className="text-warning">
        Another tool writes ratings on this account (Plex’s own stars are whole
        numbers, these are not), so Shortlist ignores all {page.rated_count} of
        them.
      </p>
    );
  }
  if (page.dislike_threshold === null) {
    return (
      <p>
        They’ve rated {page.rated_count}{" "}
        {page.rated_count === 1 ? "title" : "titles"}. Turn on{" "}
        <strong className="text-foreground">Respect Plex ratings</strong> in
        Settings to stop using the ones they disliked for picks.
      </p>
    );
  }
  const stars = page.dislike_threshold / 2;
  return (
    <p>
      They’ve rated {page.rated_count}{" "}
      {page.rated_count === 1 ? "title" : "titles"} in Plex. Anything at or
      below {stars} {stars === 1 ? "star" : "stars"} stops being used to find
      similar titles for them.
    </p>
  );
}
