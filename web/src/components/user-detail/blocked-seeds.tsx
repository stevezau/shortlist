import { useMutation } from "@tanstack/react-query";
import { Check, Plus, Search, X } from "lucide-react";
import { useState } from "react";

import { DisabledReason } from "@/components/disabled-reason";
import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { Segmented } from "@/components/fields/segmented";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { useBlockSeed, useUnblockSeed, useUserHistory } from "@/lib/queries";
import { blockedSeeds, isSeedBlocked } from "@/lib/types";
import type { BlockedSeed, TitleMatch, User, WatchItem } from "@/lib/types";

function seedLabel(seed: TitleMatch): string {
  if (!seed.title) return `TMDB ${seed.tmdb_id}`;
  const kind =
    seed.media_type === "show"
      ? "Show"
      : seed.media_type === "movie"
        ? "Movie"
        : "";
  const parts = [kind, seed.year ? String(seed.year) : ""].filter(Boolean);
  return parts.length ? `${seed.title} · ${parts.join(" · ")}` : seed.title;
}

const BLOCK_FAILED = "Couldn’t block that title. Try again.";

/** One mutation serves a whole list, so the alert has to say which title it is about. */
function notBlocked(title: string): string {
  return `“${title}” isn’t blocked.`;
}

/** Recent watches a block can key on: one with no tmdb:// GUID has nothing to key on. */
function blockable(history: WatchItem[] | undefined) {
  return (history ?? []).filter((item) => item.tmdb_id !== null);
}

/**
 * Their own recent watches, one tap to block.
 *
 * A blocked seed is nearly always a reaction to something they just watched — the film someone put on
 * for a friend, the sport, the kids' thing. Making the owner type that title into a TMDB search to
 * find a title Shortlist ALREADY KNOWS they watched is busywork, and worse, TMDB search can return a
 * different edition than the one in their library.
 *
 * Deliberately not the whole history: a wall of hundreds of titles is its own kind of useless. It
 * shows the most recent handful, already-blocked ones are marked rather than hidden (so a second
 * click isn't wasted, and you can see it worked), and the search below stays for anything older.
 */
function RecentWatchPicker({
  userId,
  blocked,
}: {
  userId: number;
  blocked: BlockedSeed[];
}) {
  const [expanded, setExpanded] = useState(false);
  const history = useUserHistory(userId);
  const block = useBlockSeed(userId);

  const candidates = blockable(history.data);
  const shown = expanded ? candidates : candidates.slice(0, 8);

  if (history.isPending) return <Skeleton className="h-16 w-full" />;
  if (history.isLoadingError) {
    return <ErrorState error={history.error} onRetry={() => void history.refetch()} />;
  }
  if (candidates.length === 0) return null;

  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Recently watched. Tap one to stop using it for their picks.
      </p>
      <div className="flex flex-wrap gap-2">
        {shown.map((item) => {
          const isBlocked = isSeedBlocked(blocked, item.tmdb_id as number, item.media_type);
          return (
            <DisabledReason
              key={`${item.tmdb_id}-${item.watched_at}`}
              reason={isBlocked ? "Already blocked" : undefined}
            >
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={isBlocked || block.isPending}
                className={`max-w-full ${isBlocked ? "opacity-50" : ""}`}
                title={isBlocked ? undefined : `Block ${item.title}`}
                onClick={() =>
                  block.mutate({
                    tmdbId: item.tmdb_id as number,
                    title: item.title,
                    mediaType: item.media_type,
                    year: item.year ?? undefined,
                  })
                }
              >
                {isBlocked ? (
                  <Check className="h-3 w-3" aria-hidden />
                ) : (
                  <Plus className="h-3 w-3" aria-hidden />
                )}
                <span className="min-w-0 truncate" title={item.title}>{item.title}</span>
                {item.year && (
                  <span className="text-muted-foreground">{item.year}</span>
                )}
              </Button>
            </DisabledReason>
          );
        })}
      </div>
      {block.isError && (
        <MutationAlert
          error={block.error}
          lead={notBlocked(block.variables.title)}
          fallback={BLOCK_FAILED}
          onRetry={() => block.mutate(block.variables)}
        />
      )}
      {candidates.length > 8 && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-7 px-2 text-xs text-muted-foreground"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "Show fewer" : `Show more (${candidates.length - 8})`}
        </Button>
      )}
    </div>
  );
}

/** Find a title on TMDB and block it, for a seed you want gone but can't reach from a trace page. */
function AddBlockedSeed({ userId }: { userId: number }) {
  const [query, setQuery] = useState("");
  const [mediaType, setMediaType] = useState<"movie" | "show">("movie");
  const [found, setFound] = useState<BlockedSeed[] | null>(null);
  const block = useBlockSeed(userId);

  const search = useMutation({
    mutationFn: (searched: { q: string; mediaType: "movie" | "show" }) =>
      api.searchTitles(searched.q, searched.mediaType),
    onSuccess: (results) => {
      // TMDB can answer without an id. There is nothing a block could key on, and POSTing null
      // would 422 — so those matches are simply not offered, the same rule the recent-watch picker
      // applies to a watch with no tmdb:// GUID.
      setFound(
        results.flatMap((match) =>
          match.tmdb_id === null ? [] : [{ ...match, tmdb_id: match.tmdb_id }],
        ),
      );
    },
  });

  const runSearch = () => search.mutate({ q: query.trim(), mediaType });
  const addBlock = (seed: Parameters<typeof block.mutate>[0]) =>
    block.mutate(seed, {
      onSuccess: () => {
        setFound(null);
        setQuery("");
      },
    });

  return (
    <div className="space-y-2 rounded-md border border-dashed p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && query.trim()) {
              event.preventDefault();
              runSearch();
            }
          }}
          placeholder="Search a title to block…"
          aria-label="Search a title to block"
          className="h-8 w-full sm:w-56"
        />
        <Segmented
          value={mediaType}
          onChange={setMediaType}
          ariaLabel="What kind of title"
          options={[
            { value: "movie", label: "Movie" },
            { value: "show", label: "TV" },
          ]}
        />
        <Button
          variant="secondary"
          size="sm"
          disabled={!query.trim() || search.isPending}
          onClick={runSearch}
        >
          <Search className="h-3.5 w-3.5" aria-hidden />
          Search
        </Button>
      </div>

      {search.isError && (
        <MutationAlert
          error={search.error}
          fallback="Couldn’t search TMDB. Check the API key in Settings, then try again."
          onRetry={runSearch}
          retryDisabled={!query.trim()}
        />
      )}

      {found !== null && found.length === 0 && !search.isError && (
        <p className="text-sm text-muted-foreground">
          TMDB has no {search.variables?.mediaType === "show" ? "show" : "film"} by that name.
        </p>
      )}

      {found?.map((result) => (
        <div
          key={result.tmdb_id}
          className="flex min-w-0 items-center justify-between gap-3 text-sm"
        >
          <span className="min-w-0 break-words">{seedLabel(result)}</span>
          <Button
            size="sm"
            variant="outline"
            className="shrink-0"
            disabled={block.isPending}
            onClick={() =>
              addBlock({
                tmdbId: result.tmdb_id,
                title: result.title,
                mediaType: result.media_type,
                year: result.year ?? undefined,
              })
            }
          >
            <Plus className="h-3.5 w-3.5" aria-hidden />
            Block
          </Button>
        </div>
      ))}
      {block.isError && (
        <MutationAlert
          error={block.error}
          lead={notBlocked(block.variables.title)}
          fallback={BLOCK_FAILED}
          onRetry={() => addBlock(block.variables)}
        />
      )}
    </div>
  );
}

/**
 * Titles that must never shape this person's recommendations.
 *
 * Blocked titles show by name rather than bare TMDB id ("tmdb 346648" means nothing to anyone), and
 * the empty state points at the trace page's block button.
 */
export function BlockedSeedsList({ user }: { user: User }) {
  const blocked = blockedSeeds(user.prefs);
  const unblock = useUnblockSeed(user.id);
  const hasRecentWatches = blockable(useUserHistory(user.id).data).length > 0;
  const stillBlocked = blocked.find(
    (seed) => seed.tmdb_id === unblock.variables?.tmdbId && seed.media_type === unblock.variables.mediaType,
  );

  return (
    <div className="space-y-4">
      <RecentWatchPicker userId={user.id} blocked={blocked} />
      <AddBlockedSeed userId={user.id} />

      {blocked.length === 0 ? (
        <p className="text-sm text-muted-foreground/70">
          Nothing blocked. {hasRecentWatches ? "Pick one of their recent watches above, search for an older title" : "Search for a title above"}, or use{" "}
          <strong>Block title</strong> on the &ldquo;How we picked&rdquo; page of any run.
        </p>
      ) : (
        <ul className="space-y-1">
          {blocked.map((seed) => (
            <li
              key={`${seed.media_type}-${seed.tmdb_id}`}
              className="flex min-w-0 items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm"
            >
              <span className="min-w-0 break-words">{seedLabel(seed)}</span>
              <Button
                variant="ghost"
                size="sm"
                className="shrink-0"
                onClick={() => unblock.mutate({ tmdbId: seed.tmdb_id, mediaType: seed.media_type })}
                title={`Use ${seed.title || "this title"} for their picks again`}
                aria-label={`Unblock ${seed.title || `TMDB ${seed.tmdb_id}`}`}
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {unblock.isError && (
        <MutationAlert
          error={unblock.error}
          lead={stillBlocked?.title ? `“${stillBlocked.title}” is still blocked.` : undefined}
          fallback="Couldn’t unblock that title. Try again."
          onRetry={() => unblock.mutate(unblock.variables)}
        />
      )}
    </div>
  );
}
