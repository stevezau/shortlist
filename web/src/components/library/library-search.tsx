import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Search, SearchX, Sparkles, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type RefObject } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { AiSearchSwitch } from "@/components/library/ai-search";
import { LetAiPick } from "@/components/library/let-ai-pick";
import { FilterBar, SortBy } from "@/components/library/library-filters";
import { Titles, TitlesLoading } from "@/components/library/library-titles";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { type AiSearch, useAiSearch } from "@/lib/library-ai";
import { FILTER_KEYS, type FilterKey, filtersFrom, narrows } from "@/lib/library-filters";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { describeSearch, readQuery, searchAsRequest } from "@/lib/library-query";
import { LIBRARY_BOX_ID, parseLike, withYear } from "@/lib/library-titles";
import { queryKeys, useLibraryFilters, useLibraryStatus } from "@/lib/queries";
import { AGENT_PROMPT_MAX, useAgentStatus } from "@/lib/rows/agent";
import { DOCS_LIBRARY_SEARCH_URL } from "@/lib/support";
import type { LibraryFilterOptions, LibraryFound, LibraryMatch } from "@/lib/types";

/** One of each kind of search: by what a title is about, by its facts, and by who is in it. */
const BY_DESCRIPTION = "people stranded in space";
const EXAMPLES = ["sci-fi rated above 7", "Tom Hanks"];

/** What a search can set in the address besides its words. */
type AddressKey = FilterKey | "media";

/** The API's limit on a search. */
const WORDS_MAX = 300;

/**
 * The owner's one box over their own library. The search, its filters, any "More like this" and whether Let AI pick
 * is open (`tab=ai`) live in the address.
 */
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
  const ai = params.get("tab") === "ai";
  const { sort: order, ...picking } = filters;
  const count = Object.values(picking).filter((value) => value !== undefined).length;
  // Until the button is pressed, open when a filter is set.
  const [toggled, setToggled] = useState<boolean | null>(null);
  const filtersOpen = toggled ?? count > 0;
  const filtersId = useId();
  const panelId = useId();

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
        // Anything done to the search closes Let AI pick.
        out.delete("tab");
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
    enabled: asked && !ai,
  });

  const aiSearch = useAiSearch(words, only, filters, ai || like ? undefined : found.data);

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
    if (!ai && read.words === words && !like && Object.keys(read.filters).length === 0) void found.refetch();
    // Searching an emptied box keeps every filter.
    else search(read.words, read.filters, next ? typed : []);
    return read.words;
  };
  const back = new URLSearchParams(params);
  back.delete("like");
  back.delete("of");

  const [text, setText] = useState(ai ? (params.get("ask") ?? "") : words);
  const [waiting, setWaiting] = useState(false);
  // Going back or forward changes the address under the box: only then do its words replace what is typed.
  const likeAt = params.get("like");
  const [seen, setSeen] = useState({ words, like: likeAt, ai });
  if (seen.words !== words || seen.like !== likeAt || seen.ai !== ai) {
    setSeen({ words, like: likeAt, ai });
    if (seen.ai !== ai) {
      if (ai) setText(params.get("ask") ?? "");
      // A request that only repeats the search goes back to the words searched. Anything typed since is kept.
      else if (text === searchAsRequest(params)) setText(words);
    }
    // Not into Let AI pick: there the box holds the request, set above.
    if (!ai && seen.words !== words) setText(words);
    // They have moved on, so a search still waiting would take them back.
    setWaiting(false);
  }

  const box = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (waiting && ready) form.current?.requestSubmit();
  }, [waiting, ready]);

  const submit = () => {
    setWaiting(!ready);
    if (!ready) return;
    const next = text.trim().slice(0, WORDS_MAX);
    if (ai && next === searchAsRequest(params)) backToSearch();
    else if (next || filtered) setText(searchFor(next));
    else {
      if (ai) change(() => {});
      box.current?.focus();
    }
  };

  const openAi = () => {
    const typedNow = text.trim();
    // What was searched for, filters included, is a start on what to ask.
    const request = (typedNow === words ? searchAsRequest(params) : typedNow).slice(0, AGENT_PROMPT_MAX);
    setText(request);
    setWaiting(false);
    setParams(
      (current) => letAiPickAddress(current, request),
      { state: { typed } },
    );
  };
  const backToSearch = () => {
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        out.delete("tab");
        return out;
      },
      { state: { typed } },
    );
    box.current?.focus();
  };
  // Kept for a reload, but never put in place of the request an answer was for.
  const keepRequest = () => {
    const request = text.trim();
    if (!ai || params.has("run") || request === (params.get("ask") ?? "")) return;
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        if (request) out.set("ask", request);
        else out.delete("ask");
        return out;
      },
      { replace: true, state: { typed } },
    );
  };

  return (
    <div className="space-y-5">
      <SearchBox
        box={box}
        form={form}
        text={text}
        ai={ai}
        panelId={panelId}
        ready={ready}
        searching={(!ai && found.isFetching) || waiting}
        onText={setText}
        onBlur={keepRequest}
        onSearch={submit}
        onAi={ai ? backToSearch : openAi}
      />
      {ai ? (
        <div id={panelId} className="space-y-6">
          <Button type="button" variant="ghost" size="sm" className="-ml-3" onClick={backToSearch}>
            <ArrowLeft aria-hidden="true" />
            Back to search
          </Button>
          <LetAiPick text={text} onText={setText} />
        </div>
      ) : (
        <>
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
              <div className="flex flex-wrap items-center gap-2">
                {/* Kept apart from a search, so "More like this" stays open when only films or shows is changed. */}
                <Segmented
                  ariaLabel="Films or shows"
                  joined
                  value={media}
                  options={MEDIA_OPTIONS}
                  onChange={(next) => pick("media", next === "both" ? "" : next)}
                />
                <Button
                  type="button"
                  variant="outline"
                  aria-expanded={filtersOpen}
                  aria-controls={filtersId}
                  onClick={() => setToggled(!filtersOpen)}
                >
                  {count > 0 ? `Filters (${count})` : "Filters"}
                </Button>
                {(filtered || order !== undefined) && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setToggled(filtersOpen);
                      change(
                        (out) => {
                          for (const key of FILTER_KEYS) out.delete(key);
                        },
                        typed.filter((key) => key === "media"),
                      );
                    }}
                  >
                    Clear filters
                  </Button>
                )}
              </div>
              <SortBy value={order ?? ""} onChange={(value) => pick("sort", value)} />
            </div>
            <div id={filtersId} hidden={!filtersOpen}>
              <FilterBar
                params={params}
                media={only}
                onChange={(key, value) => {
                  setToggled(true);
                  pick(key, value);
                }}
              />
            </div>
            {aiSearch.available && <AiSearchSwitch on={aiSearch.on} />}
            {options.data?.rated === 0 && (
              <p className="text-sm text-muted-foreground">
                Shortlist hasn’t read any IMDb scores yet. Press Check now to read them.
              </p>
            )}
          </div>
          {!asked && !options.isPending && (
            <Examples
              ready={ready}
              media={only}
              options={options.data}
              sent={aiSearch.on}
              onPick={(next) => setText(searchFor(next))}
            />
          )}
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
              <TitlesLoading />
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
                ai={aiSearch}
                onMoreLike={moreLike}
                onTakeOff={(key) => {
                  aiSearch.takeOff(key);
                  box.current?.focus();
                }}
                onSearchFor={(next) => {
                  change((out) => {
                    if (next) out.set("q", next);
                    else out.delete("q");
                  });
                  // The button pressed is gone, so the keyboard goes on from the box it changed.
                  box.current?.focus();
                }}
              />
            ))}
        </>
      )}
    </div>
  );
}

/** What the search is for and what can be typed, where the results will be. */
function Examples({
  ready,
  media,
  options,
  sent,
  onPick,
}: {
  ready: boolean;
  media: "movie" | "show" | null;
  options: LibraryFilterOptions | undefined;
  /** What is typed goes to the owner's AI. */
  sent: boolean;
  onPick: (example: string) => void;
}) {
  const status = useLibraryStatus(true, () => false).data;
  // Any first year matches every dated title, best IMDb score first: a title to say "like" about that is held.
  const best = useQuery({
    queryKey: queryKeys.libraryFound("example", media, {}),
    queryFn: () => api.searchLibraryTitles("", media, { year_from: 1850 }),
    enabled: (status?.titles ?? 0) > 0,
  });
  if (!status || status.titles === 0) return null;
  // Only a name that reads back as a name: digits and punctuation can be taken for a filter or a second part.
  const known = best.data?.found.find(
    ({ title }) =>
      /^[\p{L} ]{2,30}$/u.test(title) &&
      Object.keys(readQuery(`like ${title}`, options ?? { genres: [], age_ratings: [], countries: [] }).filters)
        .length === 0,
  );
  const examples = [
    ...(status.enabled && status.ready > 0 ? [BY_DESCRIPTION] : []),
    ...EXAMPLES,
    // Last: it arrives after the rest, and the other buttons must not move under a press.
    ...(known ? [`like ${known.title}`] : []),
  ];
  return (
    <div className="space-y-3 pt-2">
      <p className="text-sm text-muted-foreground">
        Search in your own words. Say “like” and a title, or “but not” and a title, genre or person. Try one of these:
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
        {!sent && "Nothing leaves your server. "}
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

/** The one box, with its two ways on: search the library, or ask an AI to pick from it. */
function SearchBox({
  box,
  form,
  text,
  ai,
  panelId,
  ready,
  searching,
  onText,
  onBlur,
  onSearch,
  onAi,
}: {
  box: RefObject<HTMLInputElement | null>;
  form: RefObject<HTMLFormElement | null>;
  text: string;
  /** Let AI pick is open, so the words are a request and Enter sends nothing. */
  ai: boolean;
  panelId: string;
  /** The library's genres, ages and countries are here. Until then a search waits, or "comedies" would be a title. */
  ready: boolean;
  searching: boolean;
  onText: (text: string) => void;
  onBlur: () => void;
  onSearch: () => void;
  onAi: () => void;
}) {
  return (
    <form
      ref={form}
      role="search"
      className="flex flex-wrap gap-2"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        if (!ai) onSearch();
      }}
    >
      <div className="relative min-w-0 flex-1 basis-full sm:basis-0">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute left-3.5 top-1/2 size-5 -translate-y-1/2 text-muted-foreground"
        />
        <Input
          ref={box}
          id={LIBRARY_BOX_ID}
          type="search"
          value={text}
          aria-label={ai ? "What are you looking for?" : "Title, person, genre or description"}
          maxLength={ai ? AGENT_PROMPT_MAX : WORDS_MAX}
          placeholder="Title, person, genre or description"
          className="h-12 bg-card pl-11 text-base"
          onChange={(event) => onText(event.target.value)}
          onBlur={onBlur}
        />
      </div>
      {/* Keyed, so a press that closes Let AI pick can't turn into a second, submitting press. */}
      <Button
        key={ai ? "leave" : "submit"}
        type={ai ? "button" : "submit"}
        loading={searching}
        disabled={ai && !ready}
        className="h-12 flex-1 px-6 sm:flex-none"
        onClick={ai ? onSearch : undefined}
      >
        Search
      </Button>
      <Button
        type="button"
        variant="outline"
        aria-expanded={ai}
        aria-controls={ai ? panelId : undefined}
        className="h-12 flex-1 px-4 sm:flex-none"
        onClick={onAi}
      >
        <Sparkles aria-hidden="true" />
        Let AI pick
      </Button>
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
  ai,
  onMoreLike,
  onTakeOff,
  onSearchFor,
}: {
  found: LibraryFound;
  words: string;
  media: Media;
  filtered: boolean;
  alike: boolean;
  /** The search in words, for an AI row. */
  request: string;
  ai: AiSearch;
  onMoreLike: (title: LibraryMatch) => void;
  /** Take off a part the AI read. */
  onTakeOff: (key: string) => void;
  /** Search for these words, exactly as they are. */
  onSearchFor: (words: string) => void;
}) {
  const navigate = useNavigate();
  const status = useLibraryStatus(true, () => false).data;
  const alikeTo = found.alike_to;
  const likeness = alikeTo ? (found.alike ?? []) : [];
  const read = ai.answer;
  const readParts = (
    <Parts
      parts={(read?.read ?? []).map((part) => ({ name: part.name, onTakeOff: () => onTakeOff(part.key) }))}
    />
  );
  const quickParts = <Understood parts={found.understood?.parts ?? []} onSearchFor={onSearchFor} />;
  const none = found.named.length + found.close.length + likeness.length + found.found.length === 0;
  if (none && ai.reading) {
    return (
      <div className="space-y-6">
        <AiNote ai={ai} none />
        <TitlesLoading />
      </div>
    );
  }
  if (none && !read?.found.length) {
    const hint = !filtered ? "Try other words." : words ? "Try other words or fewer filters." : "Try fewer filters.";
    return (
      <div className="space-y-6">
        <AiNote ai={ai} none />
        {read ? readParts : quickParts}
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
  if (read && read.found.length > 0) {
    const shown = new Set([...named, ...close].map((title) => `${title.media}-${title.tmdb_id}`));
    const best = read.found.filter((title) => !shown.has(`${title.media}-${title.tmdb_id}`));
    return (
      <div className="space-y-6">
        <p role="status" className="sr-only">
          Showing what your AI found.
        </p>
        {readParts}
        {named.length > 0 && (
          <Titles heading={`Titles named “${words}”`} action={makeRow} titles={named} onMoreLike={onMoreLike} />
        )}
        {close.length > 0 && (
          <Titles
            heading={`Titles spelled like “${words}”`}
            action={named.length === 0 && makeRow}
            titles={close}
            onMoreLike={onMoreLike}
          />
        )}
        {best.length > 0 && (
          <Titles
            heading="Best matches"
            action={shown.size === 0 && makeRow}
            titles={best}
            onMoreLike={onMoreLike}
          />
        )}
      </div>
    );
  }
  // "funny, without Up" is a search for "funny", so that is what the names were matched on.
  const searched = found.understood?.words ?? words;
  return (
    <div className="space-y-6">
      <AiNote ai={ai} />
      {read ? readParts : quickParts}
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
      {alikeTo && likeness.length > 0 && (
        <Titles
          heading={`Titles like ${withYear(alikeTo)}`}
          action={named.length + close.length === 0 && makeRow}
          titles={likeness}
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
          action={named.length + close.length + likeness.length === 0 && makeRow}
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

/** What the AI is doing about a search while the quick results are the ones on screen. */
function AiNote({ ai, none = false }: { ai: AiSearch; /** There are no quick results. */ none?: boolean }) {
  const quick = none ? "" : " These are the quick results.";
  if (ai.error) {
    return (
      <MutationAlert
        error={ai.error}
        fallback="Your AI couldn’t read this search."
        lead={quick.trim() || undefined}
        onRetry={ai.retry}
      />
    );
  }
  const says = ai.reading
    ? `Your AI is reading this search.${quick}`
    : ai.answer && !none
      ? `Your AI found nothing that fits all of this.${quick}`
      : "";
  return (
    <p role="status" className="text-sm text-muted-foreground empty:hidden">
      {says}
    </p>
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
  return (
    <Parts
      parts={parts.map((part) => ({
        name: `${PART_WORDS[part.kind]}${part.name}`,
        onTakeOff: () => onSearchFor(part.rest),
      }))}
    />
  );
}

function Parts({ parts }: { parts: { name: string; onTakeOff: () => void }[] }) {
  if (parts.length === 0) return null;
  return (
    <ul aria-label="What this search was read as" className="flex flex-wrap gap-2">
      {parts.map(({ name, onTakeOff }, index) => (
        <li key={index} className="min-w-0">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="h-auto min-h-8 whitespace-normal rounded-full text-left font-normal [overflow-wrap:anywhere]"
            aria-label={`Take off ${name}`}
            onClick={onTakeOff}
          >
            {name}
            <X aria-hidden="true" />
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** This page's address with Let AI pick open on `request`. An answer stays only with the request it was asked with. */
function letAiPickAddress(current: URLSearchParams, request: string): URLSearchParams {
  const out = new URLSearchParams(current);
  out.set("tab", "ai");
  if (request !== (out.get("ask") ?? "")) out.delete("run");
  if (request) out.set("ask", request);
  else out.delete("ask");
  return out;
}

/** The way on from a search that found nothing. Not offered with no AI connected. */
function LetAiLook() {
  const status = useAgentStatus();
  const [params] = useSearchParams();
  const { state } = useLocation();
  if (!status.data?.ai_ready) return null;
  const to = letAiPickAddress(params, searchAsRequest(params).slice(0, AGENT_PROMPT_MAX));
  return (
    <Button asChild variant="outline">
      <Link to={{ search: to.toString() }} state={state}>Let AI look for it</Link>
    </Button>
  );
}
