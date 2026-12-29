import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Search, SearchX, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { FilterBar, SortBy } from "@/components/library/library-filters";
import { Titles } from "@/components/library/library-titles";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { FILTER_KEYS, type FilterKey, filtersFrom, narrows } from "@/lib/library-filters";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { describeSearch, readQuery, searchAsRequest } from "@/lib/library-query";
import { parseLike, withYear } from "@/lib/library-titles";
import { queryKeys, useLibraryFilters, useLibraryStatus } from "@/lib/queries";
import { aiAccess, useAgentStatus } from "@/lib/rows/agent";
import { DOCS_LIBRARY_SEARCH_URL } from "@/lib/support";
import type { LibraryFound, LibraryMatch } from "@/lib/types";

/** One of each kind of search: by what a title is about, by its facts, and by who is in it. */
const BY_DESCRIPTION = "people stranded in space";
const EXAMPLES = ["sci-fi rated above 7", "Tom Hanks"];

/** What a search can set in the address besides its words. */
type AddressKey = FilterKey | "media";

const BOX_ID = "library-search-box";

/** The API's limit on a search. */
const WORDS_MAX = 300;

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
  const ready = !options.isPending && !options.isPlaceholderData;

  // Which filters came from typed words rather than a menu. They go when the next search is typed; a picked one stays.
  // Kept out of the address on purpose: a link someone opens is a fresh choice, so all its filters count as picked.
  const typed = (useLocation().state as { typed?: AddressKey[] } | null)?.typed ?? [];
  const change = (edit: (out: URLSearchParams) => void, stillTyped = typed) =>
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        edit(out);
        // Kept for Let AI pick: its answer is for the films or shows it was asked for, and a request that only
        // repeats the last search follows the new one.
        if (out.get("media") !== current.get("media")) out.delete("run");
        if (!out.has("run") && out.get("ask") === searchAsRequest(current)) out.delete("ask");
        return out;
      },
      { state: { typed: stillTyped } },
    );
  const pick = (key: AddressKey, value: string) =>
    change(
      (out) => {
        if (value) out.set(key, value);
        else out.delete(key);
      },
      typed.filter((one) => one !== key),
    );

  const search = (next: string, read: Partial<Record<AddressKey, string>>, replaced: AddressKey[]) => {
    const found = (["media", ...FILTER_KEYS] as const).filter((key) => key in read);
    change(
      (out) => {
        for (const key of ["q", "like", "of", ...replaced]) out.delete(key);
        if (next) out.set("q", next);
        // A typed year replaces the whole range, so an end left from before can't precede the new start.
        if ("from" in read || "to" in read) for (const key of ["from", "to"]) out.delete(key);
        for (const key of found) out.set(key, read[key] ?? "");
      },
      [...typed.filter((key) => !replaced.includes(key) && !found.includes(key)), ...found],
    );
  };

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
    change((out) => {
      out.set("like", `${title.media}-${title.tmdb_id}`);
      out.set("of", withYear(title));
    });
  };
  const likeKey = params.get("like");
  useEffect(() => {
    if (likeKey && pressed.current) heading.current?.focus();
    pressed.current = false;
  }, [likeKey]);
  const searchFor = (next: string): string => {
    const read = readQuery(next, options.data ?? { genres: [], age_ratings: [], countries: [] });
    if (read.words === words && !like && Object.keys(read.filters).length === 0) void found.refetch();
    // Searching an emptied box keeps every filter.
    else search(read.words, read.filters, next ? typed : []);
    return read.words;
  };
  const back = new URLSearchParams(params);
  back.delete("like");
  back.delete("of");

  return (
    <div className="space-y-5">
      <SearchForm
        words={words}
        media={media}
        searching={found.isFetching}
        ready={ready}
        like={likeKey}
        filtered={filtered}
        // Kept apart from a search, so "More like this" stays open when only films or shows is changed.
        onMedia={(next) => pick("media", next === "both" ? "" : next)}
        onSearch={searchFor}
        sort={<SortBy value={filters.sort ?? ""} onChange={(value) => pick("sort", value)} />}
      />
      <FilterBar
        params={params}
        media={only}
        onChange={pick}
        onClear={() =>
          change(
            (out) => {
              for (const key of FILTER_KEYS) out.delete(key);
            },
            typed.filter((key) => key === "media"),
          )
        }
      />
      {!asked && !options.isPending && <Examples ready={ready} onPick={searchFor} />}
      {like && (
        <div className="space-y-1">
          <Link
            to={{ search: back.toString() }}
            state={{ typed }}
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
            onSearchFor={(next) => {
              change((out) => {
                if (next) out.set("q", next);
                else out.delete("q");
              });
              // The button pressed is gone, so the keyboard goes on from the box it changed.
              document.getElementById(BOX_ID)?.focus();
            }}
          />
        ))}
    </div>
  );
}

/** What the search is for and what can be typed, where the results will be. */
function Examples({ ready, onPick }: { ready: boolean; onPick: (example: string) => void }) {
  const status = useLibraryStatus(true, () => false).data;
  if (!status || status.titles === 0) return null;
  const examples = status.enabled && status.ready > 0 ? [BY_DESCRIPTION, ...EXAMPLES] : EXAMPLES;
  return (
    <div className="space-y-3 pt-2">
      <p className="text-sm text-muted-foreground">
        Search in your own words. Say “like” or “without” and a title, a genre or a person to steer it. Try one of these:
      </p>
      <ul className="flex flex-wrap gap-2">
        {examples.map((example) => (
          <li key={example} className="min-w-0">
            <Button
              type="button"
              variant="outline"
              disabled={!ready}
              className="h-auto min-h-9 whitespace-normal text-left font-normal"
              onClick={() => onPick(example)}
            >
              {example}
            </Button>
          </li>
        ))}
      </ul>
      <p className="text-sm text-muted-foreground">
        Nothing leaves your server.{" "}
        <a
          href={DOCS_LIBRARY_SEARCH_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          How search works
        </a>
      </p>
    </div>
  );
}

function SearchForm({
  words,
  media,
  searching,
  ready,
  like,
  filtered,
  onMedia,
  onSearch,
  sort,
}: {
  words: string;
  media: Media;
  searching: boolean;
  /** The library's genres, ages and countries are here. Until then a search waits, or "comedies" would be a title. */
  ready: boolean;
  /** The title "More like this" is open for, as in the address. */
  like: string | null;
  /** A filter is set, so a search needs no words. */
  filtered: boolean;
  onMedia: (media: Media) => void;
  /** Returns the words left to show in the box, once any filters are read out of them. */
  onSearch: (words: string) => string;
  /** The order of the results, beside films or shows. */
  sort: ReactNode;
}) {
  const [text, setText] = useState(words);
  const [waiting, setWaiting] = useState(false);
  // Going back or forward changes the address under the form: only then do its words replace what is typed.
  const [searched, setSearched] = useState({ words, like });
  if (searched.words !== words || searched.like !== like) {
    setSearched({ words, like });
    if (searched.words !== words) setText(words);
    // They have moved on, so a search still waiting would take them back.
    setWaiting(false);
  }
  const box = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (waiting && ready) form.current?.requestSubmit();
  }, [waiting, ready]);
  return (
    <form
      ref={form}
      role="search"
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        setWaiting(!ready);
        if (!ready) return;
        const next = text.trim();
        if (next || filtered) setText(onSearch(next));
        else box.current?.focus();
      }}
    >
      <div className="flex gap-2">
        <div className="relative min-w-0 flex-1">
          <Search
            aria-hidden="true"
            className="pointer-events-none absolute left-3.5 top-1/2 size-5 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            ref={box}
            id={BOX_ID}
            type="search"
            value={text}
            aria-label="Title, person or description"
            maxLength={WORDS_MAX}
            placeholder="Title, person or description"
            className="h-12 bg-card pl-11 text-base"
            onChange={(event) => setText(event.target.value)}
          />
        </div>
        <Button type="submit" loading={searching || waiting} className="h-12 px-6">
          Search
        </Button>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <Segmented
          ariaLabel="Films or shows"
          joined
          value={media}
          options={MEDIA_OPTIONS}
          onChange={onMedia}
        />
        {sort}
      </div>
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
  onSearchFor,
}: {
  found: LibraryFound;
  words: string;
  media: Media;
  filtered: boolean;
  alike: boolean;
  /** The search in words, for an AI row. */
  request: string;
  onMoreLike: (title: LibraryMatch) => void;
  /** Search for these words, exactly as they are. */
  onSearchFor: (words: string) => void;
}) {
  const navigate = useNavigate();
  const status = useLibraryStatus(true, () => false).data;
  if (found.named.length + found.close.length + found.found.length === 0) {
    const hint = !filtered ? "Try other words." : words ? "Try other words or fewer filters." : "Try fewer filters.";
    return (
      <div className="space-y-6">
        <Understood parts={found.understood?.parts ?? []} onSearchFor={onSearchFor} />
        <EmptyState
          icon={SearchX}
          title="Nothing in your library matches."
          hint={hint}
          action={words && !alike && <LetAiLook />}
        />
      </div>
    );
  }
  // Beside the first heading, whichever list that is.
  const makeRow = !alike && words && (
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
  );
  const { named, close } = found;
  // "funny, without Up" is a search for "funny", so that is what the names were matched on.
  const searched = found.understood?.words ?? words;
  return (
    <div className="space-y-6">
      <Understood parts={found.understood?.parts ?? []} onSearchFor={onSearchFor} />
      {named.length > 0 && (
        <Titles heading={`Titles named “${searched}”`} action={makeRow} titles={named} onMoreLike={onMoreLike} />
      )}
      {close.length > 0 && (
        <Titles
          heading={`Titles spelled like “${searched}”`}
          action={named.length === 0 && makeRow}
          titles={close}
          onMoreLike={onMoreLike}
        />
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
          action={named.length + close.length === 0 && makeRow}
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
          {found.how === "words" && status?.enabled && status.ready < status.titles && (
            <p className="text-sm text-muted-foreground">Search by description starts once your titles are read.</p>
          )}
        </Titles>
      )}
    </div>
  );
}

const PART_WORDS = { like: "Like ", without: "Without ", media: "" };

/** What was read out of the words, each with a button that takes it off. */
function Understood({
  parts,
  onSearchFor,
}: {
  parts: NonNullable<LibraryFound["understood"]>["parts"];
  onSearchFor: (words: string) => void;
}) {
  if (parts.length === 0) return null;
  return (
    <ul aria-label="What this search was read as" className="flex flex-wrap gap-2">
      {parts.map((part, index) => {
        const name = `${PART_WORDS[part.kind]}${part.name}`;
        return (
          <li key={index} className="min-w-0">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="h-auto min-h-8 whitespace-normal rounded-full text-left font-normal [overflow-wrap:anywhere]"
              aria-label={`Take off ${name}`}
              onClick={() => onSearchFor(part.rest)}
            >
              {name}
              <X aria-hidden="true" />
            </Button>
          </li>
        );
      })}
    </ul>
  );
}

/** The way on from a search that found nothing. Not offered with no AI connected. */
function LetAiLook() {
  const status = useAgentStatus();
  const [params] = useSearchParams();
  const { state } = useLocation();
  if (!status.data || aiAccess(status.data) === "none") return null;
  const to = new URLSearchParams(params);
  to.set("tab", "ai");
  to.set("ask", searchAsRequest(params));
  to.delete("run");
  return (
    <Button asChild variant="outline">
      <Link to={{ search: to.toString() }} state={state}>Let AI look for it</Link>
    </Button>
  );
}
