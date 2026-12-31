import { ArrowUpDown, SlidersHorizontal } from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { QueryBoundary } from "@/components/query-boundary";
import {
  AcquisitionClaims,
  RejectedSection,
  RequestsEmptyState,
  SendingSummary,
  SentSection,
  WaitingSection,
} from "@/components/requests/request-sections";
import {
  FilterChip,
  FilterSelect,
  PeopleFilter,
  RequestTabs,
  RequestsOffBanner,
  RequestsSkeleton,
  type MediaFilter,
  type RequestView,
} from "@/components/requests/request-parts";
import { RequestPager } from "@/components/requests/request-pager";
import { WatchlistsUnread } from "@/components/requests/watchlists-unread";
import { WhoAsked } from "@/components/requests/who-asked";
import {
  ANY_LANGUAGE,
  RATING_OPTIONS,
  SORT_OPTIONS,
  VOTES_OPTIONS,
  languageOptions,
  peopleOn,
  type RequestSort,
} from "@/lib/requests/request-filters";
import { readPageSize, savePageSize } from "@/lib/requests/request-page-size";
import { arrViewFor, type ArrView } from "@/lib/requests/requests";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { TabPanel } from "@/components/ui/tabs";
import { settingBool, settingString } from "@/lib/format";
import { languageName } from "@/lib/requests/request-language";
import {
  useArrStatus,
  useClearRequests,
  useRequestAgain,
  useDeleteRequests,
  useRejectRequests,
  useRequestIds,
  useRequestsPage,
  useRestoreRequests,
  useSendRequests,
  useSettings,
  useUsers,
} from "@/lib/queries";
import { readLanguages, requestReadiness } from "@/lib/requests/requests";
import { useBatchedSend } from "@/lib/hooks/use-batched-send";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import type { RequestCandidate, RequestListParams, RequestPage, Settings } from "@/lib/types";
import { displayNameLookup } from "@/lib/people/user-names";

/** How long typing pauses before the search goes to the server. */
const SEARCH_DELAY_MS = 300;

/** Whether people can ask for a title on their Plex Watchlist. Only then is what they asked for a tab of its own. */
function canPeopleAsk(settings: Settings): boolean {
  return (
    settingBool(settings, "requests.enabled") && settingString(settings, "requests.watchlist_mode", "off") !== "off"
  );
}

/** The list a tab shows. "Who asked" lists no titles of its own; the inbox is still read, for the tab counts. */
function listOf(view: RequestView, peopleAsk: boolean): RequestListParams["status"] {
  if (view === "sent" || view === "rejected") return view;
  if (!peopleAsk) return "pending";
  return view === "suggested" ? "suggested" : "asked";
}

function tabsOf(view: RequestView, peopleAsk: boolean, counts: RequestPage["counts"] | undefined) {
  const tabs: { value: RequestView; label: string; count: number }[] = peopleAsk
    ? [
        { value: "waiting", label: "Asked for", count: counts?.asked ?? 0 },
        { value: "suggested", label: "Suggested", count: counts?.suggested ?? 0 },
      ]
    : [{ value: "waiting", label: "Waiting", count: counts?.pending ?? 0 }];
  tabs.push({ value: "sent", label: "Sent", count: counts?.sent ?? 0 });
  // Only once something has been rejected.
  if ((counts?.rejected ?? 0) > 0 || view === "rejected") {
    tabs.push({ value: "rejected", label: "Rejected", count: counts?.rejected ?? 0 });
  }
  return [...tabs, { value: "who-asked" as const, label: "Who asked", count: 0 }];
}

export function RequestsPage() {
  const settingsQuery = useSettings();
  const arrStatusQuery = useArrStatus();
  // `isPending` is the FIRST load only — a background refetch keeps the last answer on screen, so a
  // settled badge never flickers back to "Checking…" every time the poll comes round.
  const arrView = (item: RequestCandidate): ArrView =>
    arrViewFor(item, arrStatusQuery.data, arrStatusQuery.isPending);
  // `wanters` and `why[].user` are bare Plex usernames; the users list is what turns them into the
  // names the Users page shows. Nothing here waits on it — until it arrives (or if it fails) every
  // name resolves to itself, which is exactly what this page showed before.
  const usersQuery = useUsers();
  const send = useSendRequests();
  const batch = useBatchedSend();
  const reject = useRejectRequests();
  const del = useDeleteRequests();
  const restore = useRestoreRequests();
  const clear = useClearRequests();
  const again = useRequestAgain();
  const idsQuery = useRequestIds();
  // Opens on what waits for the owner, but a `?tab=sent` deep-link (e.g. the dashboard's "View the full send log")
  // lands straight on that view. `?tab=dismissed` is an accepted alias for the renamed Rejected tab.
  const [searchParams] = useSearchParams();
  const initialTab = searchParams.get("tab");
  const [view, setView] = useState<RequestView>(
    initialTab === "sent"
      ? "sent"
      : initialTab === "rejected" || initialTab === "dismissed"
        ? "rejected"
        : initialTab === "asked"
          ? "who-asked"
          : initialTab === "suggested"
            ? "suggested"
            : "waiting",
  );
  const [media, setMedia] = useState<MediaFilter>("all");
  const [chosenSort, setSort] = useState<RequestSort | null>(null);
  // Hundreds of titles can be suggested, so the ones most people want come first.
  const sort = chosenSort ?? (view === "suggested" ? "demand" : "recent");
  const [minRating, setMinRating] = useState("0");
  const [minVotes, setMinVotes] = useState("0");
  // An original-language code, "" for titles with none recorded, or ANY_LANGUAGE.
  const [language, setLanguage] = useState(ANY_LANGUAGE);
  // Whose requests to show. Empty = everyone's, so the page opens unfiltered.
  const [people, setPeople] = useState<Set<string>>(new Set());
  // Free text from the search: narrows the list to titles, or wanters, containing it. `query` is what is
  // typed; `searchText` is what the server is asked, once typing pauses. An emptied box applies at once, so a
  // cleared search never reaches the next request or leaves its chip behind.
  const [query, setQuery] = useState("");
  const settledQuery = useDebouncedValue(query, SEARCH_DELAY_MS).trim();
  const searchText = query.trim() ? settledQuery : "";
  const [pageSize, setPageSizeState] = useState(readPageSize);
  // The rating, vote and language filters live behind one Filters button rather than as always-on
  // dropdowns.
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersId = useId();
  const tabsId = useId();

  // Which list this is: any change of tab, filter or sort starts again from the first page with nothing
  // ticked. Page and selection are stored with the key they were made under, so a stale one reads as empty
  // without an effect to reset it.
  const peopleAsk = settingsQuery.data !== undefined && canPeopleAsk(settingsQuery.data);
  const listParams: Omit<RequestListParams, "limit" | "offset"> = {
    status: listOf(view, peopleAsk),
    sort,
    wanted_by: [...people].sort(),
    media_type: media === "all" ? undefined : media,
    min_rating: Number(minRating) || undefined,
    min_votes: Number(minVotes) || undefined,
    language: language === ANY_LANGUAGE ? undefined : language,
    q: searchText || undefined,
  };
  const listKey = JSON.stringify(listParams);
  const pageKey = `${listKey}|${pageSize}`;
  const [pageAt, setPageAt] = useState({ key: "", page: 0 });
  const page = pageAt.key === pageKey ? pageAt.page : 0;
  const setPage = (next: number) => setPageAt({ key: pageKey, page: next });
  const [ticked, setTicked] = useState<{ key: string; ids: Set<number> }>({ key: "", ids: new Set() });
  const selected = useMemo(() => (ticked.key === listKey ? ticked.ids : new Set<number>()), [ticked, listKey]);
  const setSelected = (update: (prev: Set<number>) => Set<number>) =>
    setTicked({ key: listKey, ids: update(selected) });

  const params: RequestListParams = { ...listParams, limit: pageSize, offset: page * pageSize };
  // Which list the first tab shows is a setting, so nothing is asked for before the settings are in.
  const requestsQuery = useRequestsPage(params, { enabled: settingsQuery.data !== undefined });
  const data = requestsQuery.data;
  // What the controls were built from is only trustworthy once the answer is for THIS request; while the
  // previous page is still showing, leave the self-healing below alone.
  const fresh = data !== undefined && !requestsQuery.isPlaceholderData;
  // The rows on screen during a change are the previous request's. Within a tab they stay, locked; another
  // tab's rows are not drawn at all, since each tab offers its own actions on them.
  const [shownStatus, setShownStatus] = useState(listParams.status);
  if (fresh && shownStatus !== listParams.status) setShownStatus(listParams.status);
  const otherTab = !fresh && shownStatus !== listParams.status;

  const togglePerson = (name: string) =>
    setPeople((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });

  const clearFilters = () => {
    setMinRating("0");
    setMinVotes("0");
    setLanguage(ANY_LANGUAGE);
    setPeople(new Set());
    setQuery("");
  };

  const toggle = (id: number) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const nameOf = useMemo(
    () => displayNameLookup(usersQuery.data),
    [usersQuery.data],
  );

  const items = useMemo(() => data?.items ?? [], [data]);
  const total = data?.total ?? 0;
  const counts = data?.counts;

  // Whether anything is hiding titles right now — drives the "Clear filters" control and the
  // "nothing clears these filters" note. The media split is excluded on purpose: its own control stays
  // on screen while a type is chosen, so it is never a hidden reason for an empty list.
  const refinements = {
    rating: minRating !== "0",
    votes: minVotes !== "0",
    language: language !== ANY_LANGUAGE,
    people: people.size > 0,
    media: media !== "all",
    search: searchText !== "",
  };
  // Whether any refinement other than `skip` is set: it can be what hides a facet value the controls miss.
  const narrowedExcept = (skip: keyof typeof refinements) =>
    Object.entries(refinements).some(([name, on]) => on && name !== skip);
  const filtered = narrowedExcept("media");

  // Which tab is really on screen. Rejected only exists once something has been rejected, and Suggested only
  // while people can ask, so a stale link — or the last rejected title being allowed again while you look at
  // it — falls back to the first tab rather than leaving the view blank.
  const tabGone =
    (view === "rejected" && fresh && !filtered && counts?.rejected === 0) ||
    (view === "suggested" && settingsQuery.data !== undefined && !peopleAsk);
  if (tabGone) setView("waiting");
  const active: RequestView = tabGone ? "waiting" : view;

  // Everyone on the server is offered; the counts beside them describe the tab you're on.
  const usernames = useMemo(
    () => (usersQuery.data ?? []).map((u) => u.username).filter(Boolean),
    [usersQuery.data],
  );
  const peopleOptions = useMemo(
    () => peopleOn(data?.people ?? [], nameOf, usernames),
    [data, nameOf, usernames],
  );
  // A name nobody on the server carries any more is dropped rather than left filtering: filtering on it
  // would empty the list with no visible chip to un-tick. While another filter is set, a name can be
  // missing only because that filter hides their titles, so it stays.
  if (
    fresh &&
    !narrowedExcept("people") &&
    [...people].some((name) => !peopleOptions.some((p) => p.name === name))
  ) {
    setPeople(new Set([...people].filter((name) => peopleOptions.some((p) => p.name === name))));
  }

  // A language nothing on the tab is in any more (its last title was just sent) is dropped rather than
  // left filtering, the same self-healing the media filter does. The facet leaves out the language filter
  // itself, but not the others: while one of them is set, a language can be missing only because that
  // filter hides its titles, and it stays so its chip can be removed.
  const offeredLanguages = languageOptions(data?.languages ?? []);
  const languageChoices =
    language === ANY_LANGUAGE || offeredLanguages.some((o) => o.value === language)
      ? offeredLanguages
      : [...offeredLanguages, { value: language, label: language ? languageName(language) : "Unknown" }];
  const activeLanguage =
    !fresh || narrowedExcept("language") || offeredLanguages.some((o) => o.value === language)
      ? language
      : ANY_LANGUAGE;
  if (activeLanguage !== language) setLanguage(activeLanguage);

  // The Movies/Shows split, scoped to the active tab and only offered when the tab mixes both types
  // (splitting an all-movies queue helps no one). A stale choice falls back to "all" once one type is gone,
  // unless another filter is what hid the other type.
  const showMediaFilter = (data?.media.movie ?? 0) > 0 && (data?.media.show ?? 0) > 0;
  if (fresh && !narrowedExcept("media") && !showMediaFilter && media !== "all") setMedia("all");

  // How many of the Filters menu's own choices are set, for the count on its button.
  const menuFiltersSet =
    (minRating !== "0" ? 1 : 0) +
    (minVotes !== "0" ? 1 : 0) +
    (activeLanguage !== ANY_LANGUAGE ? 1 : 0);
  const languageLabel = activeLanguage ? languageName(activeLanguage) : "Unknown language";

  // An action can empty the last page; land on the new last one instead of an empty page.
  const lastPage = Math.max(0, Math.ceil(total / pageSize) - 1);
  if (fresh && page > lastPage) setPageAt({ key: pageKey, page: lastPage });

  // Selection spans pages: it is the ticked ids, wherever they are. The header checkbox ticks the page.
  const selectedPending = [...selected];
  const allChecked = items.length > 0 && items.every((r) => selected.has(r.id));
  const busy =
    !fresh ||
    send.isPending ||
    batch.progress?.running === true ||
    reject.isPending ||
    del.isPending ||
    restore.isPending ||
    clear.isPending ||
    again.isPending ||
    idsQuery.isPending;

  const toggleAll = () =>
    setSelected((prev) => {
      const next = new Set(prev);
      for (const r of items) {
        if (allChecked) next.delete(r.id);
        else next.add(r.id);
      }
      return next;
    });

  // Every title the filters match, on any page. Only undecided titles can be selected, but the same
  // answer serves "Clear all" and "Allow all again".
  const matchingIds = async (): Promise<number[]> =>
    total <= items.length ? items.map((r) => r.id) : idsQuery.mutateAsync(listParams);

  const selectAllMatching = () =>
    idsQuery.mutate(listParams, {
      onSuccess: (ids) => setSelected(() => new Set(ids)),
    });

  // The "Skipped ..." notes describe the last send, so they go as soon as the owner acts again or changes the
  // list. A batch still running keeps its progress.
  const clearSendNotes = () => {
    if (!send.isPending) send.reset();
    if (batch.progress?.running !== true) batch.dismiss();
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- only a change of list should clear them
  useEffect(clearSendNotes, [listKey]);

  const act = (mutate: () => void) => {
    clearSendNotes();
    mutate();
    setSelected(() => new Set());
  };

  // A per-row decision keeps the batch someone is assembling, but must still drop the title it just
  // decided. `useSendRequests.onSuccess` doesn't return its invalidation, so `busy` goes false when
  // the POST resolves — before the refetched list arrives. In that window the row is still listed as
  // pending, so leaving its id in `selected` keeps a title that was just sent in the toolbar's count.
  const decide = (id: number, mutate: () => void) => {
    clearSendNotes();
    mutate();
    setSelected((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
  };

  const changeTab = (next: RequestView) => {
    setView(next);
    setMedia("all");
    clearFilters();
  };

  return (
    <div>
      <PageHeader
        title="Requests"
        subtitle="Titles your people want that aren’t in your library."
      />

      <SendingSummary />

      <AcquisitionClaims />

      {/* Without this a line with no "Already in" would read as checked and absent. */}
      {arrStatusQuery.isError && !arrStatusQuery.data && (
        <MutationAlert
          className="mb-5"
          error={arrStatusQuery.error}
          lead="Couldn’t check what Radarr, Sonarr or Overseerr already have."
          fallback="Try again."
          onRetry={() => void arrStatusQuery.refetch()}
        />
      )}

      {/* Whether requests are ON is a fact about the SETTING, never about whether the inbox happens
          to be empty — with the feature off and stale candidates on file, this page used to render
          the full inbox with a live Send button. Settings gets its own boundary so a cold load
          shows a skeleton rather than flashing "Requests are off" before the answer arrives. */}
      <QueryBoundary query={settingsQuery} skeleton={<RequestsSkeleton />}>
        {(settings) => {
          const requestsEnabled = settingBool(settings, "requests.enabled");
          // Whether the strongest picks go out on their own decides what the empty state can
          // promise: with this off, every qualifying title waits here instead (`requests/missing.py`
          // queues them with the reason "auto-send is off").
          const autoSend = settingBool(settings, "requests.auto_send");
          const globalTag = settingString(settings, "requests.tag");
          // Which languages count as "the owner's". Read once here rather than per tile, so one bad
          // stored value cannot make every card render a chip it shouldn't.
          const preferredLanguages = readLanguages(settings?.["requests.preferred_languages"]);
          // The chip explains a HOLD, so it only earns its place when a mode is actually holding
          // things back. On the default "any" server nothing is.
          const languageModeOn =
            settingString(settings, "requests.language_mode", "any") !== "any";
          const viaSeerr =
            requestReadiness(settings).target === "overseerr";
          // All three saved addresses: each sent title links to the app it went to, not to today's route.
          const overseerrUrl = settingString(settings, "requests.overseerr.url");
          const radarrUrl = settingString(settings, "requests.radarr.url");
          const sonarrUrl = settingString(settings, "requests.sonarr.url");
          return (
            <QueryBoundary
              query={requestsQuery}
              skeleton={<RequestsSkeleton />}
              isEmpty={(page) =>
                active !== "who-asked" &&
                !filtered &&
                // A suggestion left from when people could ask has no tab once they can't.
                page.counts.pending + (peopleAsk ? page.counts.suggested : 0) + page.counts.sent + page.counts.rejected ===
                  0
              }
              // An empty inbox still has Who asked: what people added need not be in it.
              empty={
                <div className="space-y-6">
                  <RequestTabs
                    idBase={tabsId}
                    value={active}
                    tabs={tabsOf(active, peopleAsk, undefined)}
                    onChange={changeTab}
                  />
                  <TabPanel id={tabsId} value={active}>
                    <RequestsEmptyState requestsEnabled={requestsEnabled} autoSend={autoSend} />
                  </TabPanel>
                  {active === "waiting" && <WatchlistsUnread />}
                </div>
              }
            >
              {() => (
                  <div className="space-y-6">
                    {!requestsEnabled && active !== "who-asked" && <RequestsOffBanner />}

                    {/* Three layers, top to bottom: WHICH list (tabs), how to narrow it (one toolbar), and
                        what is narrowing it right now (removable chips). It used to be six stacked rows
                        before the first title — two sets of buttons, three dropdowns, a person search,
                        and two paragraphs, one of them repeating the page subtitle. */}
                    <div className="space-y-3">
                      <RequestTabs
                        idBase={tabsId}
                        value={active}
                        // Tabs, not a long stack: with a big queue the send log would sit far below
                        // the fold and read as missing.
                        tabs={tabsOf(active, peopleAsk, counts)}
                        // Switching tabs clears every refinement so a stale "Movies" (or a name
                        // nobody on this tab carries) can't hide the list with no visible control
                        // to reset it.
                        onChange={changeTab}
                      />
                      <TabPanel id={tabsId} value={active} className="space-y-3">
                      {active === "who-asked" ? (
                        <WhoAsked watchlistsOff={!peopleAsk} />
                      ) : (
                        <>
                          {(showMediaFilter || total > 1 || filtered) && (
                            <div className="flex flex-wrap items-center gap-2">
                              {(showMediaFilter || media !== "all") && (
                                <Select aria-label="Filter by type" value={media} onChange={(event) => setMedia(event.target.value as MediaFilter)} className="w-auto text-xs"><option value="all">All types ({((data?.media.movie ?? 0) + (data?.media.show ?? 0)).toLocaleString()})</option><option value="movie">Movies ({(data?.media.movie ?? 0).toLocaleString()})</option><option value="show">Shows ({(data?.media.show ?? 0).toLocaleString()})</option></Select>
                              )}
                              {(total > 1 || filtered) && (
                                <>
                                  <PeopleFilter
                                    people={peopleOptions}
                                    selected={people}
                                    onToggle={togglePerson}
                                    query={query}
                                    onQuery={setQuery}
                                    // One person wanting everything is no filter at all, so their name is
                                    // not offered — the search still finds titles.
                                    offerPeople={peopleOptions.length > 1}
                                  />
                                  <span className="relative inline-flex items-center">
                                    <ArrowUpDown
                                      className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-muted-foreground"
                                      aria-hidden="true"
                                    />
                                    <Select
                                      aria-label="Sort"
                                      value={sort}
                                      onChange={(e) => setSort(e.target.value as RequestSort)}
                                      className="w-auto pl-8 pr-2 text-foreground"
                                    >
                                      {SORT_OPTIONS.map((option) => (
                                        <option key={option.value} value={option.value}>
                                          {option.label}
                                        </option>
                                      ))}
                                    </Select>
                                  </span>
                                  <Button
                                    variant="outline"
                                    size="sm"
                                    className="h-9 text-xs text-muted-foreground"
                                    aria-expanded={filtersOpen}
                                    aria-controls={filtersId}
                                    onClick={() => setFiltersOpen((open) => !open)}
                                  >
                                    <SlidersHorizontal aria-hidden="true" />
                                    Filters
                                    {menuFiltersSet > 0 && (
                                      <span className="rounded-full bg-raised px-1.5 text-xs font-bold tabular-nums text-foreground">
                                        {menuFiltersSet}
                                      </span>
                                    )}
                                  </Button>
                                </>
                              )}
                            </div>
                          )}
                          {filtersOpen && (total > 1 || filtered) && (
                            <div
                              id={filtersId}
                              className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-md border bg-card px-3 py-2"
                            >
                              <FilterSelect
                                label="Rating"
                                value={minRating}
                                onChange={setMinRating}
                                options={RATING_OPTIONS}
                              />
                              <FilterSelect
                                label="Votes"
                                value={minVotes}
                                onChange={setMinVotes}
                                options={VOTES_OPTIONS}
                              />
                              {/* One language is no choice at all: picking it would hide nothing. */}
                              {languageChoices.length > 1 && (
                                <FilterSelect
                                  label="Language"
                                  value={activeLanguage}
                                  onChange={setLanguage}
                                  options={[{ value: ANY_LANGUAGE, label: "Any" }, ...languageChoices]}
                                />
                              )}
                            </div>
                          )}
                          {/* Whenever ANYTHING is narrowing the list — even with one title left, when the
                              toolbar is no longer drawn. A search that emptied the list with no control
                              left to undo it pointed at a "Clear filters" that did not exist. */}
                          {filtered && (
                            <div className="flex flex-wrap items-center gap-2">
                              {searchText && (
                                <FilterChip
                                  label={`“${searchText}”`}
                                  removeLabel="Clear the search"
                                  onRemove={() => setQuery("")}
                                />
                              )}
                              {peopleOptions
                                .filter((person) => people.has(person.name))
                                .map((person) => (
                                  <FilterChip
                                    key={person.name}
                                    label={person.count ? `${person.label} (${person.count})` : person.label}
                                    removeLabel={`Stop filtering by ${person.label}`}
                                    onRemove={() => togglePerson(person.name)}
                                  />
                                ))}
                              {minRating !== "0" && (
                                <FilterChip
                                  label={`Rating ${RATING_OPTIONS.find((o) => o.value === minRating)?.label ?? minRating}`}
                                  removeLabel={`Remove the Rating ${RATING_OPTIONS.find((o) => o.value === minRating)?.label ?? minRating} filter`}
                                  onRemove={() => setMinRating("0")}
                                />
                              )}
                              {minVotes !== "0" && (
                                <FilterChip
                                  label={`Votes ${VOTES_OPTIONS.find((o) => o.value === minVotes)?.label ?? minVotes}`}
                                  removeLabel={`Remove the Votes ${VOTES_OPTIONS.find((o) => o.value === minVotes)?.label ?? minVotes} filter`}
                                  onRemove={() => setMinVotes("0")}
                                />
                              )}
                              {activeLanguage !== ANY_LANGUAGE && (
                                <FilterChip
                                  label={languageLabel}
                                  removeLabel={`Remove the ${activeLanguage ? languageName(activeLanguage) : "unknown"} language filter`}
                                  onRemove={() => setLanguage(ANY_LANGUAGE)}
                                />
                              )}
                              <button
                                type="button"
                                onClick={clearFilters}
                                className="text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:underline"
                              >
                                Clear filters
                              </button>
                            </div>
                          )}
                        {otherTab && <RequestsSkeleton />}
                        {!otherTab && (active === "waiting" || active === "suggested") && (
                          <WaitingSection
                            list={active === "suggested" ? "suggested" : peopleAsk ? "asked" : "waiting"}
                            suggestions={counts?.suggested ?? 0}
                            onSeeSuggestions={() => changeTab("suggested")}
                            items={items}
                            total={total}
                            filtered={filtered}
                            selected={selected}
                            selectedPending={selectedPending}
                            allChecked={allChecked}
                            // It only enables the checkboxes and actions, which `busy` cannot do for the
                            // checkboxes: they stay usable while a send runs, but not on the last list's rows.
                            requestsEnabled={requestsEnabled && fresh}
                            busy={busy}
                            viaSeerr={viaSeerr}
                            globalTag={globalTag}
                            preferredLanguages={preferredLanguages}
                            languageModeOn={languageModeOn}
                            arrView={arrView}
                            nameOf={nameOf}
                            send={send}
                            batch={batch}
                            reject={reject}
                            del={del}
                            toggle={toggle}
                            toggleAll={toggleAll}
                            selectAllMatching={selectAllMatching}
                            selectingAll={idsQuery.isPending}
                            selectAllError={idsQuery.error}
                            act={act}
                            decide={decide}
                            clearSelection={() => setSelected(() => new Set())}
                          />
                        )}

                        {!otherTab && active === "sent" && (
                          <SentSection
                            items={items}
                            total={total}
                            filtered={filtered}
                            onClearAll={() => void matchingIds().then((ids) => clear.mutate(ids), () => undefined)}
                            viaSeerr={viaSeerr}
                            radarrUrl={radarrUrl}
                            sonarrUrl={sonarrUrl}
                            overseerrUrl={overseerrUrl}
                            clear={clear}
                            again={again}
                            busy={busy}
                            arrView={arrView}
                            nameOf={nameOf}
                          />
                        )}

                        {!otherTab && active === "rejected" && (
                          <RejectedSection
                            items={items}
                            total={total}
                            onAllowAll={() => void matchingIds().then((ids) => restore.mutate(ids), () => undefined)}
                            restore={restore}
                            busy={busy}
                            nameOf={nameOf}
                          />
                        )}

                        {(active === "sent" || active === "rejected") && idsQuery.isError && (
                          <MutationAlert error={idsQuery.error} fallback="That didn't go through. Check the server log and try again." />
                        )}

                        {!otherTab && <RequestPager
                          total={total}
                          offset={page * pageSize}
                          shown={items.length}
                          pageSize={pageSize}
                          onPrevious={() => setPage(Math.max(0, page - 1))}
                          onNext={() => setPage(page + 1)}
                          onPageSize={(size) => {
                            savePageSize(size);
                            setPageSizeState(size);
                          }}
                        />}
                        </>
                      )}
                      </TabPanel>
                    </div>
                    {active === "waiting" && <WatchlistsUnread />}
                  </div>
              )}
            </QueryBoundary>
          );
        }}
      </QueryBoundary>
    </div>
  );
}
