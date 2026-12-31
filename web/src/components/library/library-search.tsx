import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Search } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { ForPerson, LookFurther } from "@/components/library/ai-picks";
import { AiQuestion } from "@/components/library/ai-question";
import { Examples, ExamplesForPerson } from "@/components/library/library-examples";
import { FilterBar, SortBy } from "@/components/library/library-filters";
import { Results, Tags } from "@/components/library/library-results";
import { TitlesLoading } from "@/components/library/library-titles";
import { LongerSearch } from "@/components/library/longer-search";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { useAiSearch } from "@/lib/library-ai";
import { type AddressKey, filterTags, mediaIn, requestIn, saidIn, searchedIn } from "@/lib/library-address";
import { FILTER_KEYS, filtersFrom, narrows } from "@/lib/library-filters";
import { MEDIA_OPTIONS } from "@/lib/library-media";
import { useLibraryPick, useRowFromAnswer } from "@/lib/library-pick";
import { readQuery } from "@/lib/library-query";
import { LIBRARY_BOX_ID, parseLike } from "@/lib/library-titles";
import { personName } from "@/lib/people/user-names";
import { queryKeys, useLibraryFilters, useOnPlan, useUsers } from "@/lib/queries";
import { AGENT_PROMPT_MAX, lookUps, MAY_COST, useAgentStatus } from "@/lib/rows/agent";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import { withYear } from "@/lib/title-year";
import type { LibraryFound, LibraryMatch } from "@/lib/types";

/** The API's limit on a search. A request to pick for a person can be longer. */
const WORDS_MAX = 300;

const PART_WORDS = { like: "Like ", without: "Without ", media: "" };

/**
 * The owner's one box over their own library, for anyone or for one person. The search, its filters, who it is for, any
 * "More like this" and the longer AI search's answer live in the address.
 */
export function LibrarySearch() {
  const [params, setParams] = useSearchParams();
  const said = saidIn(params);
  const words = (params.get("q") ?? "").slice(0, WORDS_MAX);
  const media = mediaIn(params);
  const only = media === "both" ? null : media;
  const like = parseLike(params.get("like"));
  const likeName = params.get("of") ?? "this title";
  const filters = filtersFrom(params);
  const filtered = narrows(filters);
  const { sort: order, ...picking } = filters;
  const count = Object.values(picking).filter((value) => value !== undefined).length;
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersId = useId();

  const agent = useAgentStatus();
  const aiReady = agent.data?.ai_ready === true;
  const onPlan = useOnPlan();
  const everyone = useUsers();
  const users = everyone.data?.filter((user) => user.enabled);
  const wanted = params.get("for");
  // With no AI there is nobody to pick for, so the search is the ordinary one.
  const forPerson = wanted !== null && agent.data?.ai_ready !== false;
  const person = users?.find((user) => String(user.id) === wanted);

  // The lists the dropdowns show, to know a genre or country when it is typed.
  const options = useLibraryFilters(only);
  const ready =
    !options.isPending && !options.isPlaceholderData && !(forPerson && (agent.isPending || everyone.isPending));

  // Which filters came from typed words rather than a menu. They go when the next search is typed; a picked one stays.
  // Kept out of the address on purpose: a link someone opens is a fresh choice, so all its filters count as picked.
  const typed = (useLocation().state as { typed?: AddressKey[] } | null)?.typed ?? [];
  const change = (edit: (out: URLSearchParams) => void, stillTyped = typed): URLSearchParams => {
    const out = new URLSearchParams(params);
    edit(out);
    // An AI's answer stays only with the search it was made for.
    if (searchedIn(out) !== searchedIn(params)) out.delete("run");
    // With every part of it taken off, what was typed is no longer searched for.
    if (!out.get("q") && !narrows(filtersFrom(out))) out.delete("say");
    setParams(out, { state: { typed: stillTyped } });
    return out;
  };
  const pick = (key: AddressKey, value: string) =>
    change(
      (out) => {
        if (value) out.set(key, value);
        else out.delete(key);
      },
      typed.filter((one) => one !== key),
    );

  const longer = useLibraryPick(params, (runId) => {
    const out = new URLSearchParams(params);
    out.set("run", String(runId));
    // After Look further, Back leads to the first results. For a person there are none.
    setParams(out, { replace: forPerson, state: { typed } });
  });
  const makeRow = useRowFromAnswer();
  /** Why the AI can't pick for this person now, or null. */
  const blocked =
    agent.data && !agent.data.library_indexed
      ? "Shortlist hasn’t read your libraries yet. Press Check now first."
      : wanted !== null && users && !person
        ? "The person this was for is turned off or gone. Choose someone else."
        : null;
  // Never picked for anyone instead of a person who can't be found: that is another request, and it can cost money.
  const canLook = aiReady && blocked === null && (wanted === null || person !== undefined);
  const lookFor = (at: URLSearchParams) => {
    if (canLook && agent.data) {
      longer.look(at, requestIn(at, options.data), person?.id ?? null, agent.data);
    }
  };
  const { answer } = longer;
  const looking = longer.running && !like;
  // Look further is gone once pressed, so the keyboard goes on from the steps above the results.
  const picks = useRef<HTMLDivElement>(null);
  const looked = useRef(false);
  const lookFurther = () => {
    looked.current = true;
    lookFor(params);
  };
  useEffect(() => {
    if (looking && looked.current) picks.current?.focus();
    looked.current = false;
  }, [looking]);
  // Results that missed make way for the AI's list, and stay when it has none.
  const quickShown = !forPerson && (like !== null || answer?.status !== "ok");
  // An answer in the address not read yet, after a reload: it may be all there is to show.
  const unread = params.has("run") && longer.run === undefined && !longer.readError;
  const asked = like !== null || words !== "" || filtered;

  const found = useQuery({
    queryKey: queryKeys.libraryFound(like ? `like ${like.of}-${like.id}` : `words ${words}`, only, filters),
    queryFn: () =>
      like ? api.getAlikeTitles(like.of, like.id, only, filters) : api.searchLibraryTitles(words, only, filters),
    enabled: asked && quickShown && (like !== null || !unread),
  });
  const aiSearch = useAiSearch(words, only, filters, quickShown && !like ? found.data : undefined);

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

  const [text, setText] = useState(said);
  const [waiting, setWaiting] = useState(false);
  // Going back or forward changes the address under the box: only then do its words replace what is typed.
  const [seen, setSeen] = useState({ said, like: likeKey, wanted });
  if (seen.said !== said || seen.like !== likeKey || seen.wanted !== wanted) {
    setSeen({ said, like: likeKey, wanted });
    if (seen.said !== said) setText(said);
    // They have moved on, so a search still waiting would take them back.
    setWaiting(false);
  }

  const searchFor = (next: string) => {
    const read = readQuery(next, options.data);
    const set = (["media", ...FILTER_KEYS] as const).filter((key) => key in read.filters);
    if (next === said && !like && (params.has("say") || set.length === 0)) {
      if (forPerson) lookFor(params);
      else if (params.has("run")) change((out) => out.delete("run"));
      else void found.refetch();
      return;
    }
    const out = change(
      (edited) => {
        for (const key of ["q", "say", "like", "of", ...typed]) edited.delete(key);
        if (read.words) edited.set("q", read.words);
        if (read.words !== next) edited.set("say", next);
        // A typed year replaces the whole range, so an end left from before can't precede the new start.
        if ("from" in read.filters || "to" in read.filters) for (const key of ["from", "to"]) edited.delete(key);
        for (const key of set) edited.set(key, read.filters[key] ?? "");
      },
      set,
    );
    if (forPerson) lookFor(out);
  };

  const box = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (waiting && ready) form.current?.requestSubmit();
  }, [waiting, ready]);
  const longest = forPerson ? AGENT_PROMPT_MAX : WORDS_MAX;
  const submit = () => {
    setWaiting(!ready);
    if (!ready) return;
    const next = text.trim().slice(0, longest);
    if (!next && !filtered) {
      box.current?.focus();
      return;
    }
    setText(next);
    searchFor(next);
  };
  const tryExample = (example: string) => {
    setText(example);
    searchFor(example);
  };

  const takeOff = (act: () => void) => () => {
    act();
    // The button pressed is gone, so the keyboard goes on from the box.
    box.current?.focus();
  };
  const tags = [
    // Picked films or shows is said by the control itself.
    ...filterTags(params)
      .filter(({ keys }) => !keys.includes("media") || typed.includes("media"))
      .map(({ name, keys }) => ({
        name,
        onTakeOff: takeOff(() =>
          change(
            (out) => {
              for (const key of keys) out.delete(key);
            },
            typed.filter((key) => !keys.includes(key)),
          ),
        ),
      })),
    ...(!asked || !quickShown || like
      ? []
      : aiSearch.answer
        ? aiSearch.answer.read.map((part) => ({ name: part.name, onTakeOff: takeOff(() => aiSearch.takeOff(part.key)) }))
        : understood(found.data).map((part) => ({
            name: `${PART_WORDS[part.kind]}${part.name}`,
            onTakeOff: takeOff(() =>
              change((out) => {
                if (!out.has("say")) out.set("say", said);
                if (part.rest) out.set("q", part.rest);
                else out.delete("q");
              }),
            ),
          }))),
  ];

  const none =
    found.data !== undefined &&
    [found.data.named, found.data.close, found.data.alike, found.data.found, aiSearch.answer?.found].every(
      (titles) => !titles?.length,
    );
  const placeholder = forPerson ? "What are they in the mood for?" : "Title, person, genre or description";

  return (
    <div className="space-y-5">
      <form
        ref={form}
        role="search"
        className="flex flex-wrap gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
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
            aria-label={placeholder}
            maxLength={longest}
            placeholder={placeholder}
            className="h-12 bg-card pl-11 text-base"
            onChange={(event) => setText(event.target.value)}
          />
        </div>
        <Button
          type="submit"
          // Free again once something else is typed, so a long search never holds up the next one.
          loading={(quickShown && found.isFetching) || waiting || (looking && text.trim() === said)}
          className="h-12 flex-1 px-6 sm:flex-none"
        >
          Search
        </Button>
      </form>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
          {/* Changing one starts another search, and the AI does one at a time: its run would be paid for and lost. */}
          <fieldset disabled={longer.running} className="flex min-w-0 flex-wrap items-center gap-2">
            {(aiReady || forPerson) && (
              <ForPerson
                value={wanted}
                users={users}
                onChange={(id) =>
                  change((out) => {
                    for (const key of ["for", "like", "of"]) out.delete(key);
                    if (id) out.set("for", id);
                  })
                }
              />
            )}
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
              onClick={() => setFiltersOpen(!filtersOpen)}
            >
              {count > 0 ? `Filters (${count})` : "Filters"}
            </Button>
            {(filtered || order !== undefined) && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() =>
                  change((out) => {
                    for (const key of FILTER_KEYS) out.delete(key);
                    if (typed.includes("media")) out.delete("media");
                  }, [])
                }
              >
                Clear filters
              </Button>
            )}
          </fieldset>
          {quickShown && <SortBy value={order ?? ""} onChange={(value) => pick("sort", value)} />}
        </div>
        <fieldset id={filtersId} hidden={!filtersOpen} disabled={longer.running} className="min-w-0">
          <FilterBar params={params} media={only} onChange={pick} />
        </fieldset>
        {agent.data?.ai_ready === false && (
          <p className="text-sm text-muted-foreground">
            <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
              Connect an AI
            </Link>{" "}
            to search better by mood, or to pick for someone.
          </p>
        )}
        {forPerson && blocked && <p className="text-sm text-warning">{blocked}</p>}
        {forPerson && person && !blocked && (
          <p className="text-sm text-muted-foreground">
            Your AI goes by what {personName(person)} has watched and leaves those titles out. Takes a minute or two.
            {!onPlan && ` ${MAY_COST}`}
          </p>
        )}
        {options.data?.rated === 0 && (
          <p className="text-sm text-muted-foreground">
            Shortlist hasn’t read any IMDb scores yet. Press Check now to read them.
          </p>
        )}
        <Tags tags={tags} disabled={longer.running} />
      </div>
      <p role="status" className="sr-only">
        {looking
          ? `Looking for titles. ${plural(lookUps(longer.run?.steps ?? []).length, "look-up")} so far`
          : answer?.status === "ok" && !like
            ? `Found ${plural(answer.picks.length, "title")}`
            : ""}
      </p>
      <div
        ref={picks}
        tabIndex={-1}
        className="scroll-mt-32 space-y-5 empty:hidden focus:outline-none md:scroll-mt-20"
      >
        {!forPerson && !quickShown && (
          <BackTo params={params} without={["run"]} typed={typed} onGo={() => box.current?.focus()}>
            Back to the first results
          </BackTo>
        )}
        {!like && (
          <LongerSearch
            pick={longer}
            request={requestIn(params, options.data)}
            forPerson={forPerson}
            users={users}
            onRetry={() => lookFor(params)}
            onMakeRow={
              agent.data &&
              ((made) => agent.data && makeRow(made, requestIn(params, options.data), media, agent.data))
            }
          />
        )}
      </div>
      {forPerson ? (
        <>
          {agent.isError && <ErrorState error={agent.error} onRetry={() => void agent.refetch()} />}
          {everyone.isError && <ErrorState compact error={everyone.error} onRetry={() => void everyone.refetch()} />}
          {person && !blocked && !words && !filtered && !answer && !looking && (
            <ExamplesForPerson ready={ready} onPick={tryExample} />
          )}
          {person && !blocked && (words || filtered) && !params.has("run") && !looking && (
            <p className="text-sm text-muted-foreground">Press Search to pick for {personName(person)}.</p>
          )}
        </>
      ) : (
        <>
          {!asked && !options.isPending && (
            <Examples
              ready={ready}
              media={only}
              options={options.data}
              sent={aiReady && aiSearch.on === true}
              onPick={tryExample}
            />
          )}
          {aiSearch.helps && aiSearch.on === false && <AiQuestion onAnswered={() => box.current?.focus()} />}
          {like && (
            <div className="space-y-1">
              <BackTo params={params} without={["like", "of"]} typed={typed}>
                {words ? "Back to your search" : "Back to search"}
              </BackTo>
              {longer.running && (
                <p className="text-sm text-muted-foreground">Your AI is still working on your search.</p>
              )}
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
            quickShown &&
            (found.isPending ? (
              <TitlesLoading />
            ) : found.data === undefined ? (
              <ErrorState error={found.error} onRetry={() => void found.refetch()} />
            ) : (
              <Results
                found={found.data}
                words={words}
                filtered={filtered}
                alike={like !== null}
                ai={aiSearch}
                onMoreLike={moreLike}
                action={
                  words &&
                  !like &&
                  canLook &&
                  !looking &&
                  !aiSearch.reading &&
                  (none || aiSearch.helps) && <LookFurther onPlan={onPlan} onLook={lookFurther} />
                }
              />
            ))}
        </>
      )}
    </div>
  );
}

/** A link to the same search with part of the address left out. */
function BackTo({
  params,
  without,
  typed,
  onGo,
  children,
}: {
  params: URLSearchParams;
  without: string[];
  typed: AddressKey[];
  onGo?: () => void;
  children: string;
}) {
  const back = new URLSearchParams(params);
  for (const key of without) back.delete(key);
  return (
    <Link
      to={{ search: back.toString() }}
      state={{ typed }}
      onClick={onGo}
      className="inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground"
    >
      <ArrowLeft aria-hidden="true" className="size-4" />
      {children}
    </Link>
  );
}

/** What the server read "like" and "without" as. */
const understood = (found: LibraryFound | undefined) => found?.understood?.parts ?? [];
