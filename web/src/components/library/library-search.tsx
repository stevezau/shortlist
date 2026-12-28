import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Search, SearchX } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { FilterBar } from "@/components/library/library-filters";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { TitlePoster } from "@/components/title-poster";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { clearFilters, filtersFrom, narrows } from "@/lib/library-filters";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { describeSearch, readQuery } from "@/lib/library-query";
import { queryKeys, useLibraryFilters, useLibraryStatus } from "@/lib/queries";
import type { LibraryFound, LibraryMatch } from "@/lib/types";

/** The API's limit on a search. */
const WORDS_MAX = 300;

/** `movie-949`, as `?like=` holds it. */
function parseLike(like: string | null): { of: "movie" | "show"; id: number } | null {
  const match = /^(movie|show)-(\d+)$/.exec(like ?? "");
  return match ? { of: match[1] as "movie" | "show", id: Number(match[2]) } : null;
}

function withYear(title: LibraryMatch): string {
  // Plex names some shows with their year, such as "V (2009)".
  return title.year && !title.title.endsWith(`(${title.year})`) ? `${title.title} (${title.year})` : title.title;
}

/** "Rated PG-13, IMDb 8.3, Rotten Tomatoes 87% critics, 92% audience", with only what is known. */
function scores(title: LibraryMatch): string {
  const percent = (value: number) => `${Math.round(value * 10)}%`;
  const rotten = [
    title.rt_critic !== null && `${percent(title.rt_critic)} critics`,
    title.rt_audience !== null && `${percent(title.rt_audience)} audience`,
  ].filter(Boolean);
  return [
    title.content_rating && `Rated ${title.content_rating}`,
    title.imdb !== null && `IMDb ${title.imdb.toFixed(1)}`,
    rotten.length > 0 && `Rotten Tomatoes ${rotten.join(", ")}`,
  ]
    .filter(Boolean)
    .join(", ");
}

/** The owner's search of their own library. The search, its filters and any "More like this" live in the address. */
export function LibrarySearch() {
  const [params, setParams] = useSearchParams();
  const words = params.get("q") ?? "";
  const chosen = params.get("media");
  const media: Media = chosen === "movie" || chosen === "show" ? chosen : "both";
  const only = media === "both" ? null : media;
  const like = parseLike(params.get("like"));
  const likeName = params.get("of") ?? "this title";
  const filters = filtersFrom(params);
  const filtered = narrows(filters);
  const asked = like !== null || words !== "" || filtered;

  // The lists the dropdowns show, to know a genre or country when it is typed.
  const options = useLibraryFilters(only);

  const search = (next: string, nextMedia: Media, typed: Record<string, string>) =>
    setParams((current) => {
      const out = new URLSearchParams(current);
      for (const key of ["q", "media", "like", "of"]) out.delete(key);
      if (next) out.set("q", next);
      // A typed year replaces the whole range, so an end left from before can't precede the new start.
      if ("from" in typed || "to" in typed) for (const key of ["from", "to"]) out.delete(key);
      if (nextMedia !== "both") out.set("media", nextMedia);
      for (const [key, value] of Object.entries(typed)) out.set(key, value);
      return out;
    });

  // Kept apart from a search, so "More like this" stays open when only films or shows is changed.
  const setMedia = (next: Media) =>
    setParams((current) => {
      const out = new URLSearchParams(current);
      if (next === "both") out.delete("media");
      else out.set("media", next);
      return out;
    });

  const found = useQuery({
    queryKey: queryKeys.libraryFound(like ? `like ${like.of}-${like.id}` : `words ${words}`, only, filters),
    queryFn: () =>
      like ? api.getAlikeTitles(like.of, like.id, only, filters) : api.searchLibraryTitles(words, only, filters),
    enabled: asked,
  });

  // The button pressed is gone with the old results, so the keyboard goes on from the new heading.
  const heading = useRef<HTMLHeadingElement>(null);
  const pressed = useRef(false);
  const moreLike = (title: LibraryMatch) => {
    pressed.current = true;
    setParams((current) => {
      const out = new URLSearchParams(current);
      out.set("like", `${title.media}-${title.tmdb_id}`);
      out.set("of", withYear(title));
      return out;
    });
  };
  const likeKey = params.get("like");
  useEffect(() => {
    if (likeKey && pressed.current) heading.current?.focus();
    pressed.current = false;
  }, [likeKey]);
  const back = new URLSearchParams(params);
  back.delete("like");
  back.delete("of");

  return (
    <div className="space-y-5">
      <SearchForm
        words={words}
        media={media}
        searching={found.isFetching}
        filtered={filtered}
        onMedia={asked ? setMedia : null}
        onSearch={(next, nextMedia) => {
          const read = readQuery(next, options.data ?? { genres: [], age_ratings: [], countries: [] });
          const same = read.words === words && nextMedia === media && !like;
          if (same && Object.keys(read.filters).length === 0) void found.refetch();
          else {
            const { media: named, ...typed } = read.filters;
            search(read.words, (named as Media | undefined) ?? nextMedia, typed);
          }
          return read.words;
        }}
      />
      <FilterBar
        params={params}
        media={only}
        onChange={(key, value) =>
          setParams((current) => {
            const out = new URLSearchParams(current);
            if (value) out.set(key, value);
            else out.delete(key);
            return out;
          })
        }
        onClear={() => setParams((current) => clearFilters(current))}
      />
      {like && (
        <div className="space-y-1">
          <Link
            to={{ search: back.toString() }}
            className="inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground"
          >
            <ArrowLeft aria-hidden="true" className="size-4" />
            {words ? "Back to your search" : "Back to search"}
          </Link>
          <h2
            ref={heading}
            tabIndex={-1}
            className="scroll-mt-32 text-lg font-semibold [overflow-wrap:anywhere] focus:outline-none md:scroll-mt-20"
          >
            Like {likeName}
          </h2>
        </div>
      )}
      {asked &&
        (found.isPending ? (
          <div role="status" aria-label="Searching" className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
            {[0, 1, 2, 3].map((n) => (
              <Skeleton key={n} className="h-36 w-full" />
            ))}
          </div>
        ) : found.data === undefined ? (
          <ErrorState error={found.error} onRetry={() => void found.refetch()} />
        ) : (
          <Results
            found={found.data}
            words={words}
            media={media}
            filtered={filtered}
            alike={like !== null}
            request={describeSearch(words, filters, only)}
            onMoreLike={moreLike}
          />
        ))}
    </div>
  );
}

function SearchForm({
  words,
  media,
  searching,
  filtered,
  onMedia,
  onSearch,
}: {
  words: string;
  media: Media;
  searching: boolean;
  /** A filter is set, so a search needs no words. */
  filtered: boolean;
  /** Applies films or shows to the results on screen; null while there are none. */
  onMedia: ((media: Media) => void) | null;
  /** Returns the words left to show in the box, once any filters are read out of them. */
  onSearch: (words: string, media: Media) => string;
}) {
  const id = useId();
  const [text, setText] = useState(words);
  const [choice, setChoice] = useState(media);
  // Going back or forward changes the address under the form: only then do its words replace what is typed.
  const [address, setAddress] = useState({ words, media });
  if (address.words !== words || address.media !== media) {
    setAddress({ words, media });
    if (address.words !== words) setText(words);
    setChoice(media);
  }
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        const next = text.trim();
        if (next || filtered) setText(onSearch(next, choice));
      }}
    >
      <div className="space-y-2">
        <Label htmlFor={id}>Title, person or description</Label>
        <div className="flex max-w-2xl gap-2">
          <Input
            id={id}
            type="search"
            value={text}
            aria-describedby={`${id}-hint`}
            maxLength={WORDS_MAX}
            placeholder="slow, sad films about losing someone, or sci-fi rated above 7"
            onChange={(event) => setText(event.target.value)}
          />
          <Button type="submit" loading={searching} disabled={text.trim() === "" && !filtered}>
            {!searching && <Search aria-hidden="true" />}
            Search
          </Button>
        </div>
        <p id={`${id}-hint`} className="text-sm text-muted-foreground">
          Nothing leaves your server.
        </p>
      </div>
      <Segmented
        ariaLabel="Films or shows"
        joined
        value={choice}
        options={MEDIA_OPTIONS}
        onChange={(next) => {
          setChoice(next);
          onMedia?.(next);
        }}
      />
    </form>
  );
}

function Results({
  found,
  words,
  media,
  filtered,
  alike,
  request,
  onMoreLike,
}: {
  found: LibraryFound;
  words: string;
  media: Media;
  filtered: boolean;
  alike: boolean;
  /** The search in words, for an AI row. */
  request: string;
  onMoreLike: (title: LibraryMatch) => void;
}) {
  const navigate = useNavigate();
  const status = useLibraryStatus(true, () => false).data;
  if (found.named.length + found.close.length + found.found.length === 0) {
    const hint = !filtered ? "Try other words." : words ? "Try other words or fewer filters." : "Try fewer filters.";
    return <EmptyState icon={SearchX} title="Nothing in your library matches." hint={hint} />;
  }
  return (
    <div className="space-y-6">
      {!alike && words && (
        <Button
          type="button"
          variant="outline"
          onClick={() =>
            void navigate("/rows/new/full?template=ai-agent", {
              state: { agent_prompt: request, ...(media === "both" ? {} : { media }) },
            })
          }
        >
          Make an AI row from this
        </Button>
      )}
      {found.named.length > 0 && (
        <Titles heading={`Titles named “${words}”`} titles={found.named} onMoreLike={onMoreLike} />
      )}
      {found.close.length > 0 && (
        <Titles heading={`Titles spelled like “${words}”`} titles={found.close} onMoreLike={onMoreLike} />
      )}
      {found.found.length > 0 && (
        <Titles
          heading={
            alike || found.how === "filters"
              ? null
              : found.how === "words"
                ? "Titles with those words"
                : "Closest matches"
          }
          titles={found.found}
          onMoreLike={onMoreLike}
        >
          {found.total != null && (
            <p className="text-sm text-muted-foreground">
              {found.total > found.found.length
                ? `The first ${found.found.length} of ${found.total.toLocaleString()} titles. Add a filter to narrow them down.`
                : plural(found.total, "title")}
            </p>
          )}
          {found.how === "words" && status && !status.enabled ? (
            <p className="text-sm text-muted-foreground">
              Search by description is off.{" "}
              <Link to="/settings#sources" className="underline underline-offset-2 hover:text-foreground">
                Turn it on
              </Link>
            </p>
          ) : found.how === "words" && status && status.ready < status.titles ? (
            <p className="text-sm text-muted-foreground">Search by description starts once your titles are read.</p>
          ) : null}
        </Titles>
      )}
    </div>
  );
}

function Titles({
  heading,
  titles,
  onMoreLike,
  children,
}: {
  /** Null where the list already has a heading above it. */
  heading: string | null;
  titles: LibraryMatch[];
  onMoreLike: (title: LibraryMatch) => void;
  children?: ReactNode;
}) {
  const id = useId();
  return (
    <section className="space-y-3" aria-labelledby={heading ? `${id}-heading` : undefined}>
      {heading && (
        <h2 id={`${id}-heading`} className="text-lg font-semibold [overflow-wrap:anywhere]">
          {heading}
        </h2>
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
                {scores(title) && <p className="text-xs">{scores(title)}</p>}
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
