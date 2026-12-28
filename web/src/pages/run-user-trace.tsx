/** "How we picked for {name}" — the whole run for one person, as ONE connected flow you can read
 *  top to bottom, per library. A server can have several libraries (Movies, 4K Movies, TV Shows,
 *  custom-named), so real library NAMES are the tabs; picking a tab shows that library's run end to
 *  end: what they watched there → the seeds we pulled from it (and why each one mattered) → every
 *  place we searched, each title in and out with the reason it stayed or fell → what we finally put
 *  in the row and why. If the run failed for this person, the error leads. The trace blob is large,
 *  so it's fetched on demand for this page only. */
import {
  Ban,
  AlertTriangle,
  ArrowRight,
  Bookmark,
  Check,
  ChevronRight,
  Clock,
  Globe,
  History,
  Filter,
  Inbox,
  ListOrdered,
  Search,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { BackLink } from "@/components/back-link";
import { EmptyState, QueryBoundary } from "@/components/query-boundary";
import { PageHeader } from "@/components/page-header";
import { AgentLookups } from "@/components/rows/agent/agent-lookups";
import { RowName } from "@/components/rows/row-name";
import { themedName } from "@/lib/rows/collections";
import { rowDisplayName } from "@/lib/runs/run-rows";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, plural } from "@/lib/format";
import { provenanceLabel, sourceLabel } from "@/lib/runs/pick-provenance";
import { Button } from "@/components/ui/button";
import { Tabs, TabPanel } from "@/components/ui/tabs";
import {
  useBlockSeed,
  useCollections,
  useRun,
  useRunSharedRowTrace,
  useRunUserTrace,
} from "@/lib/queries";
import { ApiError } from "@/lib/api";
import { scrollBehavior } from "@/lib/scroll-behavior";
import {
  EXCLUSIONS_SKIPPED_NOTE,
  coldPool,
  buildLibraries,
  fateLabel,
  orderingRows,
  requestFoundInLabel,
  requestNote,
  requestResultLabel,
  shortlistBreakdown,
  mediaGroupLabel,
  mediaLabel,
  sourceRole,
  watchedSummary,
  webMechanism,
  type LibraryView,
  type WebSearch,
} from "@/lib/runs/trace";
import { traceReadingLine, useScrollSpy } from "@/lib/hooks/use-scroll-spy";
import type {
  Pick,
  RunLibraryBreakdown,
  RunUserTraceResponse,
  TraceRatings,
  TraceRequest,
  TraceRequestOutcome,
  TraceReturn,
  TraceSeed,
  TraceSeedQuery,
  TraceSource,
  TraceWatch,
  TraceWeb,
  TraceSelection,
  TraceWatchlistTitle,
} from "@/lib/types";
import { coarseHitArea } from "@/lib/hit-area";
import { cn } from "@/lib/utils";
import { personName } from "@/lib/people/user-names";

/** Rows filled from a list Shortlist already holds. Nothing is searched for or ranked for them. */
const LEDGER_DECISIONS: ReadonlySet<TraceSelection["decision"]> = new Set(["requests", "watchlist"]);

/** What the request subsystem did with each wanted-but-missing title, keyed "<tmdb_id>:<media>".
 *  Page-scoped (one run, one user) so a deep return row can overlay "→ requested from Radarr" onto a
 *  "not in your libraries" drop without threading the map through every source/query component. */
const RequestsContext = createContext<Record<string, TraceRequestOutcome>>({});

function useRequestOutcome(
  tmdbId: number,
  media: string,
): TraceRequestOutcome | undefined {
  return useContext(RequestsContext)[`${tmdbId}:${media}`];
}

/** Media types as they read mid-sentence. Written out: lowercasing the tab labels gives "tv shows" and
 *  cannot pluralise "Movies & shows". */
const MEDIA_IN_PROSE: Record<string, { titles: string; libraries: string }> = {
  movie: { titles: "movies", libraries: "movie libraries" },
  show: { titles: "TV shows", libraries: "TV libraries" },
  both: { titles: "movies and TV shows", libraries: "movie and TV libraries" },
};

const FIRST_SHOWN = 10;

/** The first ten of a long list, and a button for the rest. */
function FirstTen<T>({ items, children }: { items: T[]; children: (shown: T[]) => ReactNode }) {
  const [all, setAll] = useState(false);
  return (
    <>
      {children(all ? items : items.slice(0, FIRST_SHOWN))}
      {items.length > FIRST_SHOWN && (
        <button type="button" className={cn(quietButton, coarseHitArea)} aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${items.length.toLocaleString()}`}
        </button>
      )}
    </>
  );
}

const quietButton = "mt-1 rounded-sm text-xs text-muted-foreground hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

export function RunUserTracePage() {
  // Serves BOTH traces. A shared row runs the same pipeline minus the per-person history stage and
  // returns the same shape, with the row's title standing in for the person — so forking this view
  // would mean maintaining the whole trace twice to render identical stages.
  const { id, userId, rowSlug } = useParams();
  const runId = Number(id);
  const uid = Number(userId);
  const isRow = rowSlug !== undefined;
  const valid =
    Number.isFinite(runId) && (isRow ? Boolean(rowSlug) : Number.isFinite(uid));
  // Both hooks always run — hooks cannot be called conditionally — and `enabled` decides which one
  // actually fetches.
  const userQuery = useRunUserTrace(runId, uid, valid && !isRow);
  const rowQuery = useRunSharedRowTrace(runId, rowSlug ?? "", valid && isRow);
  const query = isRow ? rowQuery : userQuery;
  // A 404 here means the run has no such shared row: nothing to retry, and the server's own words
  // ("no such shared row in this run") are not a sentence for a person. Whether the run built ANY
  // shared row decides which true sentence to say, so the run is read only once that is the question.
  const rowNotInRun =
    isRow && rowQuery.error instanceof ApiError && rowQuery.error.status === 404;
  const run = useRun(runId, rowNotInRun);
  const collections = useCollections();
  const traced = isRow ? collections.data?.find((row) => row.slug === rowSlug) : undefined;
  // An agent row's configured name is a placeholder for the list's name, so the list's is filled in.
  const rowName = (traced?.theme_mode === "agent" ? themedName(traced, traced.name) : traced?.name) || undefined;
  // Every row's configured name by slug, for the same reason: the trace's own `selection` entries
  // carry slugs, and printing one in prose reads as a stray token. Kept as the template — each
  // section below is one library's story, so `RowName` fills `{library_name}` there.
  const rowNames = useMemo(
    () =>
      Object.fromEntries(
        (collections.data ?? []).flatMap((row) =>
          row.name.trim() ? [[row.slug, row.theme_mode === "agent" ? themedName(row, row.name) : row.name] as const] : [],
        ),
      ),
    [collections.data],
  );
  // Each row's request window by slug, so a request dropped as `too_old` can say how many days the
  // row keeps a landed title — the trace records the verdict, not the setting behind it.
  const rowWindows = useMemo(
    () =>
      Object.fromEntries(
        (collections.data ?? []).map(
          (row) => [row.slug, row.requests_window_days] as const,
        ),
      ),
    [collections.data],
  );

  return (
    <div className="space-y-6">
      {!valid ? (
        <EmptyState
          title="That trace doesn’t exist"
          hint="The link may be wrong, or the run was removed."
          action={<BackLink to="/runs" label="Back to all runs" />}
        />
      ) : rowNotInRun ? (
        <EmptyState
          title={
            run.data && run.data.shared_rows.length === 0
              ? "This run built no shared rows"
              : `This row was not part of run #${runId}`
          }
          hint="The run’s page lists every row it did build."
          action={<BackLink to={`/runs/${runId}`} label={`Back to run #${runId}`} />}
        />
      ) : (
        <QueryBoundary
          query={query}
          skeleton={<TraceSkeleton />}
          isEmpty={(d) => isEmptyTrace(d)}
          empty={
            <EmptyState
              title={rowSlug ? "Nothing was recorded for this row" : "Nothing was recorded for this person"}
              hint="The run stopped before anything was gathered, or no trace was kept."
            />
          }
        >
          {(data) => (
            <div className="space-y-6">
              <TraceView
                data={data}
                userId={uid}
                rowName={rowName}
                rowNames={rowNames}
                rowWindows={rowWindows}
                sharedRow={isRow}
                agentRow={isRow && traced?.theme_mode === "agent"}
                runId={runId}
              />
              {(collections.data ?? [])
                .filter(
                  (row) =>
                    row.theme_mode === "agent" &&
                    (isRow ? row.slug === rowSlug : (data.breakdown ?? []).some((b) => b.row_slug === row.slug)),
                )
                .map((row) => (
                  <AgentLookups key={row.id} collection={row} userId={isRow ? undefined : uid} />
                ))}
            </div>
          )}
        </QueryBoundary>
      )}
    </div>
  );
}

/** A trace is worth showing if it has ANY stage, an error or a skip reason to explain, or a delivered ending. */
function isEmptyTrace(d: RunUserTraceResponse): boolean {
  const t = d.trace ?? {};
  const hasStages = Boolean(
    t.history || (t.seeds ?? []).length || (t.gathers ?? []).length,
  );
  return !hasStages && !d.error && !d.reason && (d.breakdown ?? []).length === 0;
}

function TraceSkeleton() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-10 w-96 max-w-full" />
      <Skeleton className="h-[28rem] w-full" />
    </div>
  );
}

/** `userId` is optional so the trace renders standalone in tests and anywhere the id is unknown;
 *  without it the per-seed "don't seed" action simply isn't offered, since it has nobody to act on. */
export function TraceView({
  data,
  userId,
  rowName,
  rowNames = {},
  rowWindows = {},
  sharedRow = false,
  agentRow = false,
  runId,
}: {
  data: RunUserTraceResponse;
  userId?: number;
  /** For a SHARED row: its name as the run page shows it, so the two never disagree about what the
   *  row is called. `display_name` carries a per-LIBRARY rendered title ("Popular Movies on Home Server"),
   *  which would name the whole row after one of its libraries. */
  rowName?: string;
  /** Every row's name by SLUG, for the shortlist and delivery lines — the trace records slugs.
   *  Optional so the view still renders standalone; unknown slugs fall back to the slug itself. */
  rowNames?: Record<string, string>;
  /** Each requests row's `requests_window_days` by slug, for the "landed more than N days ago"
   *  verdict. Optional: without it the window is described, not counted. */
  rowWindows?: Record<string, number>;
  /** A shared row belongs to nobody, so the person-framed copy in this view is wrong for it. */
  sharedRow?: boolean;
  /** A shared AI agent row: nobody's viewing was read or counted for it. */
  agentRow?: boolean;
  /** The run this trace belongs to; when known, the title line leads with a "Run #N /" breadcrumb. */
  runId?: number;
}) {
  const name = rowName || personName(data);
  const libraries = useMemo(() => buildLibraries(data), [data]);
  const [active, setActive] = useState(libraries[0]?.key ?? "");
  const current = libraries.find((l) => l.key === active) ?? libraries[0];
  // Element ids come from the position: a library's name can hold spaces, which would break
  // `aria-controls`.
  const currentTab = String(current ? libraries.indexOf(current) : 0);

  return (
    <RequestsContext.Provider value={data.requests ?? {}}>
      <div className="space-y-6">
        <PageHeader
          className="mb-0"
          title={
            <>
              {runId !== undefined && (
                <>
                  <Link to={`/runs/${runId}`} className="font-normal text-muted-foreground hover:text-foreground">
                    Run #{runId}
                  </Link>
                  <span className="font-normal text-faint-foreground">{" / "}</span>
                </>
              )}
              How Shortlist picked for {sharedRow ? rowDisplayName(name) || name : name}
            </>
          }
        />

        {data.error && <ErrorBanner error={data.error} sharedRow={sharedRow} />}
        {/* Gated on the STATUS, not on `reason` alone: the engine also sets `reason` on an `ok`
            person to say why their rows hold what they held last night, and a full, correct
            delivery trace must not be called a skip. `cold_start` keeps the banner: that person
            really did get no row. */}
        {data.status !== "ok" && data.reason && !data.error && (
          <SkipBanner reason={data.reason} sharedRow={sharedRow} />
        )}
        {data.status === "ok" && data.reason && !data.error && (
          <p className="text-sm text-muted-foreground">{data.reason}</p>
        )}

        {/* The banner above already says why there is nothing here. Blaming a legacy run for a
            deliberate skip would be a second, wrong explanation stacked on the right one. An `ok`
            person carrying a reason was still DELIVERED, so they have libraries and never reach
            this branch. */}
        {libraries.length === 0 && !data.reason ? (
          <EmptyState
            title="No per-library detail for this run"
            hint="This run recorded an outcome but not the per-library flow."
          />
        ) : libraries.length === 0 ? null : (
          <>
            <LibraryTabs
              libraries={libraries}
              value={currentTab}
              onSelect={setActive}
            />
            {current && (
              <TabPanel id={LIBRARY_TABS_ID} value={currentTab}>
                <LibraryFlow
                  lib={current}
                  sharedRow={sharedRow}
                  agentRow={agentRow}
                  userId={userId}
                  ratings={data.trace?.history?.ratings}
                  selection={(data.trace?.selection ?? []).filter(
                    (e) => e.library === current.label,
                  )}
                  rowNames={rowNames}
                  rowWindows={rowWindows}
                  exclusionsSkipped={data.trace?.exclusions_skipped}
                />
              </TabPanel>
            )}
          </>
        )}
      </div>
    </RequestsContext.Provider>
  );
}

/** How many searches actually ran for this library, across every source.
 *
 *  From each source's `searched` count, never from `queries.length`: that list is a capped display
 *  sample, so counting it reported a 30-seed run as "searched 12". */
function searchesRun(lib: LibraryView): number {
  return lib.sources.reduce((n, src) => n + mediaSearches(src, lib.media), 0);
}

/** A tab's media is one string, and "both" means it covers every type — so sum the lot there. */
function mediaSearches(src: TraceSource, media: string): number {
  const per = src.searched ?? {};
  if (media && media !== "both" && per[media] != null) return per[media];
  return Object.values(per).reduce((n, v) => n + v, 0);
}

/** True when any source ran more searches than the trace kept a record of, so the step can say
 *  "showing 12 of 30" instead of quietly presenting the sample as the whole. */
function searchesSampled(lib: LibraryView): boolean {
  return lib.sources.some((src) => {
    const shown = (src.queries ?? []).length;
    return shown > 0 && mediaSearches(src, lib.media) > shown;
  });
}

/** Every candidate this library saw, grouped by what became of it, with the numbers each verdict
 *  rested on. This is the part that makes the step a trace rather than a summary: the counts alone
 *  never answered "so why isn't X in my row", which is the only question worth opening this page for.
 *
 *  Long groups are collapsed behind a <details> — a filtered-out group can run to hundreds, and the
 *  step above it is the headline, not a list to scroll past. */
function ShortlistTitles({ lib }: { lib: LibraryView }): ReactNode {
  const requests = useContext(RequestsContext);
  const { total, sampled, groups } = shortlistBreakdown(lib);
  if (total === 0) return null;
  // The trace records a SAMPLE of each source's returns (12 seeds x 25 returns each), so "all N
  // candidates" would be false on any user with more — a title missing from every group below would
  // read as one that was never a candidate. `searchesSampled` catches the other half: seeds beyond
  // the twelfth contribute no returns at all.
  const partial = sampled || searchesSampled(lib);
  return (
    <div className="mt-3 space-y-2">
      <p className="text-sm font-medium">
        {partial
          ? `What happened to the ${plural(total, "returned title")} the run recorded`
          : `What happened to all ${plural(total, "title")} the searches returned`}
      </p>
      {partial && (
        <p className="text-xs text-muted-foreground">
          Only a sample of each source&rsquo;s results is recorded, so a missing title may not have been rejected.
        </p>
      )}
      <div className="divide-y border-t">
        {groups.map((group) => {
          const kept = group.fate === "kept";
          return (
            <details key={group.fate} open={kept} className="group py-2">
              <summary className="flex cursor-pointer list-none items-center gap-1.5 text-sm [&::-webkit-details-marker]:hidden">
                <ChevronRight
                  aria-hidden="true"
                  className="h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90"
                />
                <span className={cn("font-medium", kept && "text-success")}>
                  {kept ? "Made the cut" : fateLabel(group.fate)}
                </span>{" "}
                <span className="text-muted-foreground">
                  ({group.titles.length.toLocaleString()})
                </span>
              </summary>
              <div className="pl-5">
              <FirstTen items={group.titles}>{(shown) => (
              <ul className="mt-2 space-y-0.5">
                {shown.map((t) => (
                  <li
                    key={t.tmdb_id}
                    className="flex flex-wrap items-baseline gap-x-2 text-xs"
                  >
                    <span className={cn(!kept && "text-muted-foreground")}>
                      {t.title}
                      {t.year ? ` (${t.year})` : ""}
                    </span>
                    {t.rating != null && (
                      <span className="text-muted-foreground">
                        rated {t.rating.toFixed(1)}
                      </span>
                    )}
                    {/* The release-date multiplier actually applied — the answer to "why did a 2003
                        title beat a 2024 one". Hidden at 1, where the setting changed nothing. */}
                    {t.age_weight != null && t.age_weight !== 1 && (
                      <span className="tabular-nums text-muted-foreground">
                        {t.age_weight > 1
                          ? `release date +${Math.round((t.age_weight - 1) * 100)}% for age`
                          : `release date \u00d7${t.age_weight.toFixed(2)}`}
                      </span>
                    )}
                    {/* This group IS the Radarr/Sonarr pool, so say what was asked for and what was
                        not — the two halves of the product were never joined up on screen. */}
                    {(() => {
                      // Keyed "<tmdb_id>:<media>" — the pair, because a tmdb_id is NOT unique on
                      // its own (`uq_request_candidate_title` is (tmdb_id, media_type)). Falling back
                      // to the movie key would report a movie's request against a show of the same id.
                      const note = requestNote(
                        requests[`${t.tmdb_id}:${t.media}`],
                      );
                      return note ? (
                        <span className="text-primary/80">{note}</span>
                      ) : null;
                    })()}
                  </li>
                ))}
              </ul>
              )}</FirstTen>
              </div>
            </details>
          );
        })}
      </div>
    </div>
  );
}

/**
 * A row's NAME for these lines, from its slug.
 *
 * `TraceSelection.row` is the slug the engine writes (`rows/ledger.py`: `"row": spec.slug`), and both
 * lines below lead with it in bold — so a row configured as "✨ {library_name} Picked for You"
 * announced itself as **picked** in the middle of a sentence written for a person. `rowNames` is
 * the collections list keyed by slug; the slug remains the fallback for a row that has since been
 * deleted, where there is no name left to show. The entry is one library's, so that library fills
 * `{library_name}` — "📬 Movies you asked for", not "📬 you asked for".
 */
function rowLabel(entry: TraceSelection, rowNames: Record<string, string>): ReactNode {
  return (
    <RowName
      name={rowNames[entry.row] || entry.row}
      libraryName={entry.library}
    />
  );
}

/** What the release-date weight and the pool cap did to this library's shortlist. */
function shortlistBody(
  entries: TraceSelection[],
  rowNames: Record<string, string>,
): ReactNode {
  if (entries.length === 0) return null;
  return (
    <ul className="space-y-3">
      {entries.map((entry) => (
        <li key={entry.row} className="space-y-1 text-sm">
          <p>
            {rowLabel(entry, rowNames)}
            {entry.candidates != null && (
              <>
                {": "}
                {plural(entry.candidates, "title")} made the shortlist here
                {entry.cut_cap
                  ? `, cut to at most ${entry.cut_cap} per media type, strongest first.`
                  : "."}
              </>
            )}
          </p>
          <p className="text-muted-foreground">
            {entry.recency && entry.recency < 0
              ? `Older titles were favoured by ${Math.round(-entry.recency * 100)}%, in the cut as well as the order.`
              : entry.recency
              ? `Newer titles were favoured by ${Math.round(entry.recency * 100)}%, in the cut as well as the order.`
              : "Release date was ignored."}
          </p>
        </li>
      ))}
    </ul>
  );
}

/** Whether the row was actually re-picked tonight, and what to do if it wasn't. This is the fact
 *  that was missing entirely: most nights a row is redelivered untouched and the page looked
 *  identical to a rebuild, so "I changed a setting and nothing moved" was unanswerable. */
function deliveryNote(
  entries: TraceSelection[],
  rowNames: Record<string, string>,
): ReactNode {
  // A row that was simply rebuilt has nothing to explain.
  const explained = entries.filter((entry) => decisionLine(entry));
  if (explained.length === 0) return null;
  return (
    <ul className="mb-3 space-y-1.5 text-sm">
      {explained.map((entry) => (
        <li key={entry.row}>
          {rowLabel(entry, rowNames)}{" "}
          <span
            className={
              !entry.below_min && (entry.decision === "carried_forward" || entry.decision === "held_idle")
                ? "text-muted-foreground"
                : "text-foreground"
            }
          >
            {decisionLine(entry)}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Why a row with a minimum is not in this library. */
function belowMinimumLine({ found, needed }: { found: number; needed: number }): string {
  const fit = found === 0 ? "No titles fit" : found === 1 ? "Only 1 title fits" : `Only ${found} titles fit`;
  return `${fit}, and this row needs ${needed}, so it isn’t shown.`;
}

function decisionLine(entry: TraceSelection): string {
  if (entry.below_min) return belowMinimumLine(entry.below_min);
  const line = cadenceLine(entry);
  return entry.rewatch && entry.rewatches !== undefined
    ? `${line} ${rewatchLine(entry)}`.trim()
    : line;
}

/** A watch-it-again row is built from history, so the count of finished titles is what explains a
 *  row topped up with new ones — and the cooldown is the other half of that count. */
function rewatchLine(entry: TraceSelection): string {
  const n = entry.rewatches ?? 0;
  const held = entry.cooling
    ? ` (${entry.cooling} finished in the last ${plural(entry.rewatch_cooldown_days ?? 0, "day")} were left out)`
    : "";
  return `It had ${plural(n, "title")} they've finished to choose from${held}; new suggestions fill any room left.`;
}

function cadenceLine(entry: TraceSelection): string {
  const every = entry.rebuild_every_days;
  switch (entry.decision) {
    case "carried_forward":
      return `Not re-picked tonight: last run's titles were redelivered unchanged${
        every ? `. This row's titles refresh every ${plural(every, "day")}` : ""
      }. Lower “Titles refresh every”, or change a setting that decides its titles, to refresh it sooner.`;
    case "held_idle":
      return `It was this row's night to refresh, but they haven't watched anything since it was built, so it was left alone${
        entry.idle_hold_days
          ? `. It refreshes anyway once it is ${plural(entry.idle_hold_days, "day")} old`
          : ""
      }. Turn down “Hold for inactive people” to refresh it regardless.`;
    case "settings_changed":
      return "Rebuilt now because a setting that decides its titles changed.";
    case "seed_moved":
      return "Rebuilt from scratch because the watch it was named after changed.";
    case "refreshed":
      return "Refresh night: the strongest picks stayed, the weakest were swapped for new ones.";
    case "cold_start": {
      const pool = coldPool(entry.drawn_from, "the server's top-rated titles");
      return entry.rewatch
        ? `Too little watch history to search from, so ${pool} stand in for new suggestions.`
        : `Too little watch history, so it was filled from ${pool}.`;
    }
    case "sources_unreadable":
      return "Left as it was: not every request source could be read on this run.";
    case "requests":
      return "Their own requests that have landed, newest first. Nothing is searched for or ranked. “What they asked for” above lists every one.";
    case "watchlist":
      return "Built from their own Plex watchlist, in watchlist order. Only titles in the library that they haven't watched. Nothing is searched for or ranked.";
    default:
      return "";
  }
}

function ErrorBanner({ error, sharedRow }: { error: string; sharedRow: boolean }) {
  return (
    <div className="flex items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4">
      <AlertTriangle
        className="mt-0.5 h-5 w-5 shrink-0 text-destructive-text"
        aria-hidden="true"
      />
      <div className="space-y-1">
        <p className="text-sm font-medium text-destructive-text">
          This run failed for this {sharedRow ? "row" : "person"}
        </p>
        <p className="text-sm text-muted-foreground">
          The stages below show how far the run got before it stopped.
        </p>
        <pre className="mt-1 whitespace-pre-wrap break-words font-mono text-xs text-muted-foreground">
          {error}
        </pre>
      </div>
    </div>
  );
}

function SkipBanner({ reason, sharedRow }: { reason: string; sharedRow: boolean }) {
  return (
    <div className="rounded-lg border bg-muted/40 p-4 text-sm">
      <span className="font-medium">Skipped this {sharedRow ? "row" : "person"}: </span>
      <span className="text-muted-foreground">{reason}</span>
    </div>
  );
}

// ── Tabs ────────────────────────────────────────────────────────────────────

const LIBRARY_TABS_ID = "trace-library";

function LibraryTabs({
  libraries,
  value,
  onSelect,
}: {
  libraries: LibraryView[];
  /** The open library's position, which is also each tab's value. */
  value: string;
  onSelect: (key: string) => void;
}) {
  return (
    <Tabs
      id={LIBRARY_TABS_ID}
      ariaLabel="Libraries"
      value={value}
      onChange={(position) => {
        const library = libraries[Number(position)];
        if (library) onSelect(library.key);
      }}
      options={libraries.map((lib, position) => ({
        value: String(position),
        label: lib.label,
        // The run page lists one row at a time ("30"); this adds up every row built in the library.
        title: `Titles delivered in ${lib.label}, across every row`,
        count: lib.delivered.reduce((n, b) => n + b.picks.length, 0) || "—",
      }))}
    />
  );
}

// ── One library's whole flow ──────────────────────────────────────────────────

interface FlowStepDef {
  /** Stable per-library id, used for the anchor and scroll-spy. */
  id: string;
  n: number;
  icon: LucideIcon;
  /** Short label for the left rail. */
  rail: string;
  /** A count shown as a chip next to the rail label and step title (omit to hide). */
  count?: number;
  /** What `count` counts, singular then plural. Every count names its unit: the stages count seeds,
   *  searches and titles, and a bare "6" beside a title count read as six titles found. */
  unit?: readonly [string, string];
  title: string;
  /** What the step found, read from the closed heading. Defaults to the count. */
  result?: string;
  /** What went wrong in the step. In the heading too, so folding it never hides it. */
  problem?: string;
  subtitle?: string;
  body: ReactNode;
}

const TITLES = ["title", "titles"] as const;

/** What failed or was lost in the searches, for the closed heading. */
function searchProblem(lib: LibraryView): string | undefined {
  const all = [...lib.sources, ...lib.web.flatMap((w) => (w.source ? [w.source] : []))];
  const failed = all.filter((s) => s.status === "failed").length;
  const missing = all.filter((s) => s.status === "unavailable").length;
  const partial = all.filter((s) => s.status === "ok" && s.detail).length;
  const lost = lib.web.reduce((n, w) => n + (w.trace?.failed_seeds?.length ?? 0), 0);
  const parts = [
    failed > 0 ? `${plural(failed, "source")} failed` : "",
    missing > 0 ? `${plural(missing, "source")} not set up` : "",
    partial > 0 ? `part of ${plural(partial, "search", "searches")} failed` : "",
    lost > 0 ? `${plural(lost, "web search", "web searches")} skipped` : "",
    lib.web.some((w) => w.trace?.hint) ? "the AI reply was unusable" : "",
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(", ") : undefined;
}

/** A stage's count and its unit. (`Pick` here is the delivered-pick type, so not the utility.) */
type StepCount = { count?: number; unit?: readonly [string, string] };

/** "6 searches", "1 title" — a chip's count with its unit. */
function countLabel(step: StepCount): string {
  const n = step.count ?? 0;
  if (!step.unit) return String(n);
  return plural(n, step.unit[0], step.unit[1]);
}

function LibraryFlow({
  lib,
  userId,
  ratings,
  selection = [],
  exclusionsSkipped,
  rowNames = {},
  rowWindows = {},
  sharedRow = false,
  agentRow = false,
}: {
  lib: LibraryView;
  userId?: number;
  ratings?: TraceRatings;
  selection?: TraceSelection[];
  exclusionsSkipped?: string[];
  rowWindows?: Record<string, number>;
  /** Row slug → the row's configured name, so the shortlist and delivery lines can name a row the
   *  way the owner does rather than by its slug. Empty is safe: the slug is the fallback. */
  rowNames?: Record<string, string>;
  /** A SHARED row belongs to nobody, so every "they / their" in this flow is wrong for it — and it
   *  records no per-person history stage at all, by design. */
  sharedRow?: boolean;
  agentRow?: boolean;
}) {
  const prose = MEDIA_IN_PROSE[lib.media] ?? MEDIA_IN_PROSE.both;
  const placesSearched = lib.sources.length + (lib.web.length > 0 ? 1 : 0);
  const totalWatched = lib.watchedMovies + lib.watchedShows;
  const deliveredCount = lib.delivered.reduce((n, b) => n + b.picks.length, 0);
  // Cold start pulls the highest-rated titles on the server, so there's no seed, no search fan-out, and
  // no taste-based ranking to explain — the flow says that plainly instead of implying a search that
  // never ran. Detected from the only source being `cold_start`.
  const coldSource = lib.sources.find((s) => s.source === "cold_start");
  const isCold = coldSource !== undefined;
  const coldFrom = coldSource?.drawn_from;
  // "Popular titles" only when popularity is all these rows drew on.
  const popularOnly = !coldFrom?.some((origin) => origin !== "popular");
  // A requests or watchlist row searches nothing: its titles come from a list. So each gets one step
  // of its own, and when this library holds only such rows the watched/searched/shortlisted/ordered
  // steps are dropped — they would narrate a search that never ran. A library holding both kinds
  // keeps the full flow and adds these steps before delivery.
  const ledgerEntries = selection.filter((e) => LEDGER_DECISIONS.has(e.decision));
  const pickEntries = selection.filter(
    (e) => !LEDGER_DECISIONS.has(e.decision) && e.decision !== "sources_unreadable",
  );
  // A row left alone for an unreadable source searched for nothing either; it only gets its delivery line.
  const ledgerOnly = selection.length > 0 && pickEntries.length === 0;
  const ledgerRows = new Set(ledgerEntries.map((e) => e.row));
  const rankedRows = lib.delivered.filter((b) => !ledgerRows.has(b.row_slug));
  // A shared row is a tally of what people watched: nothing is searched for or scored. Runs that did
  // search for one recorded their sources, and keep the search steps.
  const tallied = sharedRow && placesSearched === 0;
  // The shortlist each row was picked from tonight, summed across this library's rows — the same
  // per-row sum the delivered count is, so the two can be read as one funnel. `candidates` is what
  // the pre-rank cut LEFT (engine: `len(sub)` of the cut pool), not what survived filtering before it.
  const shortlisted = pickEntries.some((e) => e.candidates != null)
    ? pickEntries.reduce((n, e) => n + (e.candidates ?? 0), 0)
    : undefined;
  // Seeds when the run resolved any; otherwise the watched total. Never one quantity under another's
  // name: the unit says which this is.
  const watchedCount: StepCount =
    lib.seeds.length > 0
      ? { count: lib.seeds.length, unit: ["title searched", "titles searched"] }
      : totalWatched > 0
        ? { count: totalWatched, unit: ["title watched", "titles watched"] }
        : { count: lib.watched.length, unit: ["recent watch", "recent watches"] };
  const searches = searchesRun(lib);
  const found = [...lib.sources, ...lib.web.flatMap((w) => (w.source ? [w.source] : []))].reduce(
    (n, src) => n + src.contributed,
    0,
  );
  const searchedCount: StepCount = isCold
    ? { count: deliveredCount, unit: TITLES }
    : searches > 0
      ? { count: searches, unit: ["search", "searches"] }
      : { count: placesSearched, unit: ["place", "places"] };
  const ledgerSteps: Omit<FlowStepDef, "n">[] = ledgerEntries.map((entry) =>
    entry.decision === "watchlist"
      ? {
          id: `${lib.key}-watchlist-${entry.row}`,
          icon: Bookmark,
          rail: "Watchlist",
          count: entry.delivered,
          unit: TITLES,
          title: "What was on their watchlist",
          subtitle: `${plural(entry.candidates ?? 0, "saved title")} looked at`,
          body: <WatchlistTable titles={entry.watchlist ?? []} />,
        }
      : {
          id: `${lib.key}-requests-${entry.row}`,
          icon: Inbox,
          rail: "Asked for",
          count: entry.delivered,
          unit: TITLES,
          title: "What they asked for",
          subtitle: `${plural(entry.candidates ?? entry.requests?.length ?? 0, "request")} looked at`,
          body: (
            <RequestsTable
              requests={entry.requests ?? []}
              // The run's own setting first: the row may have been edited since that night.
              windowDays={entry.requests_window_days ?? rowWindows[entry.row]}
            />
          ),
        },
  );
  // Seeds are pure recency: the distinct titles someone watched most recently, newest first, which
  // is also what a separate "what they watched" panel would show, so there is one panel. Seeds are
  // the richer object (they carry recency + drive the search), so they lead; we fall back to the raw
  // recent-watch sample only when nothing resolved to a seed.
  const recentBody = (
    <>
      {lib.seeds.length > 0 ? (
        <SeedList seeds={lib.seeds} userId={userId} />
      ) : lib.watched.length > 0 ? (
        <WatchList watched={lib.watched} />
      ) : (
        <Muted>
          {isCold
            ? `Too little watch history here to search from, so Shortlist used ${coldPool(coldFrom, "what's popular on the server")} (below).`
            : sharedRow
              ? "Pooled across everyone in this row's audience. No single person's history is read for a shared row."
              : "No recent watches recorded here. Searches may use another media type."}
        </Muted>
      )}
      {/* A watch that is silently ABSENT from the seed list above is the hardest thing to explain
          about a run. When their own rating is the reason, say so here rather than leaving a gap. */}
      <RatedOutList watched={lib.watched} ratings={ratings} />
    </>
  );
  const deliveredStep: Omit<FlowStepDef, "n"> = {
    id: `${lib.key}-delivered`,
    icon: ArrowRight,
    rail: "Delivered",
    count: deliveredCount,
    unit: TITLES,
    title: `What went in ${lib.label}, and why`,
    body:
      lib.delivered.length > 0 ? (
        <>
          {deliveryNote(selection, rowNames)}
          <DeliveredList delivered={lib.delivered} exclusionsSkipped={exclusionsSkipped} />
        </>
      ) : (
        <>
          {deliveryNote(
            selection.filter((e) => e.decision === "sources_unreadable" || e.below_min),
            rowNames,
          )}
          <Muted>Nothing was delivered to this library this run.</Muted>
        </>
      ),
  };
  // Steps are numbered by position so the ranking step can be omitted for cold start without leaving a
  // gap in the sequence.
  const pickSteps: Omit<FlowStepDef, "n">[] = [
    {
      id: `${lib.key}-watched`,
      icon: History,
      rail: "Watched recently",
      ...watchedCount,
      problem: ratings?.enabled && !ratings.trusted ? "Plex ratings not used" : undefined,
      title: sharedRow
        ? `What the server watched in ${lib.label}`
        : `What they watched recently in ${lib.label}`,
      subtitle: sharedRow
        ? "A shared row is built from what several people watched, pooled, so it records no single person's history. The titles below cleared the row's minimum number of watchers."
        : isCold
          ? `${watchedSummary(lib) || "Not enough watched here yet"}. Too little to recommend from, so this is a cold start.`
          : [
              totalWatched > 0
                ? `${watchedSummary(lib)}. Their latest watches are below, newest first.`
                : "Their latest watches, newest first.",
              placesSearched > 0 ? "Each is searched for similar titles in the next step." : "",
            ]
              .filter(Boolean)
              .join(" "),
      body: recentBody,
    },
    ...(placesSearched === 0
      ? []
      : [
          {
            id: `${lib.key}-searched`,
            icon: Search,
            rail: isCold ? (popularOnly ? "Popular titles" : "Top-rated titles") : "Searched",
            ...searchedCount,
            result: !isCold && found > 0 ? `${countLabel(searchedCount)}, ${found.toLocaleString()} found` : undefined,
            problem: searchProblem(lib),
            title: isCold
              ? `What Shortlist pulled for ${lib.label}`
              : "Where Shortlist searched",
            subtitle: isCold
              ? `Too little history to search from, so Shortlist pulled ${coldPool(coldFrom)}.`
              : lib.sharedSearch
                ? `Searched in every source for ${prose?.titles}, and shared across your ${prose?.libraries}.`
                : `Each title is searched in every source.${
                    searchesSampled(lib)
                      ? " The per-search detail below is a sample. The count above is every search that ran."
                      : ""
                  }`,
            body: (
              <SourcesFlow
                sources={lib.sources}
                web={lib.web}
                discoverGenres={lib.discoverGenres}
              />
            ),
          },
        ]),
    // What SURVIVED, and what the release-date weight did to it. Between search and order because
    // that is where it happens: filtering and the pool cut decide what can be ordered at all.
    ...(isCold || pickEntries.length === 0
      ? []
      : [
          {
            id: `${lib.key}-shortlisted`,
            icon: Filter,
            rail: "Shortlisted",
            count: shortlisted,
            unit: TITLES,
            title: "What survived the cut",
            subtitle:
              "Filtered (already watched, wrong library, excluded genres), then cut to the strongest few per media type.",
            body: (
              <>
                {shortlistBody(pickEntries, rowNames)}
                <ShortlistTitles lib={lib} />
              </>
            ),
          },
        ]),
    // How the titles were ORDERED. Not shown for cold start (no taste ranking runs; the picks are
    // just the top-rated titles, in rating order).
    ...(isCold
      ? []
      : [
          tallied
            ? {
                id: `${lib.key}-ranked`,
                icon: ListOrdered,
                rail: "Counted",
                title: "How these titles were chosen",
                subtitle: "Counted from what people watched. Nothing is searched for or scored.",
                body: <RankingExplainer delivered={rankedRows} sharedRow />,
              }
            : {
                id: `${lib.key}-ranked`,
                icon: ListOrdered,
                rail: "Ordered",
                // Ordering scores the whole shortlist and drops nothing; the row then takes the top few.
                count: shortlisted,
                unit: TITLES,
                title: "How the shortlist was ordered",
                subtitle: "Scored and ordered by code.",
                body: <RankingExplainer delivered={rankedRows} sharedRow={sharedRow} />,
              },
        ]),
  ];
  const defs: Omit<FlowStepDef, "n">[] = ledgerOnly || agentRow
    ? [deliveredStep, ...ledgerSteps]
    : [deliveredStep, ...pickSteps, ...ledgerSteps];
  // The answer leads and stays open (step 0); the steps behind it start closed.
  const steps: FlowStepDef[] = defs.map((def, n) => ({ ...def, n }));
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const reveal = (id: string) => setOpened((was) => new Set(was).add(id));
  const toggle = (id: string) =>
    setOpened((was) => {
      const next = new Set(was);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const stepPicker = useRef<HTMLLabelElement>(null);
  // A pixel of slack: a jump lands on the line, give or take a fraction.
  const active = useScrollSpy(steps.map((s) => s.id), () => traceReadingLine(stepPicker.current) + 1);
  const highlight = useRef<{ section: HTMLElement; timer: ReturnType<typeof setTimeout> } | null>(null);
  useEffect(() => () => {
    if (highlight.current) {
      clearTimeout(highlight.current.timer);
      delete highlight.current.section.dataset.navigationHighlight;
      highlight.current = null;
    }
  }, [lib.key]);

  const jumpToStep = (id: string) => {
    const section = document.getElementById(id);
    const picker = stepPicker.current;
    if (!section || !picker) return;
    reveal(id);
    // The picker sticks below the app header. Measure it so wrapped labels and zoom do not
    // put the destination heading underneath either bar.
    const offset = traceReadingLine(picker);
    section.querySelector<HTMLElement>("h2")?.focus({ preventScroll: true });
    window.scrollTo({
      top: Math.max(0, window.scrollY + section.getBoundingClientRect().top - offset),
      behavior: scrollBehavior(),
    });
    if (highlight.current) {
      clearTimeout(highlight.current.timer);
      delete highlight.current.section.dataset.navigationHighlight;
    }
    section.dataset.navigationHighlight = "true";
    highlight.current = { section, timer: setTimeout(() => {
      delete section.dataset.navigationHighlight;
      highlight.current = null;
    }, 1400) };
  };

  return (
    <div className="flex flex-col gap-4 md:flex-row md:gap-6">
      <label ref={stepPicker} className="sticky top-16 z-10 flex items-center gap-3 rounded-md border bg-background p-2 text-sm md:hidden">Jump to step
        <Select aria-label="Trace step" value={active || steps[0]?.id} className="min-w-0 flex-1" onChange={(event) => jumpToStep(event.target.value)}>
          {steps.map((step) => <option key={step.id} value={step.id}>{step.n > 0 ? `${step.n}. ` : ""}{step.rail}</option>)}
        </Select>
      </label>
      <StepRail steps={steps} active={active} onPick={reveal} />
      <div className="min-w-0 flex-1 space-y-4">
        {steps.slice(0, 1).map((step) => (
          <div key={step.id} className="rounded-xl border bg-card">
            <FlowStep step={step} open />
          </div>
        ))}
        {steps.length > 1 && (
          <div className="divide-y rounded-xl border bg-card">
            {steps.slice(1).map((step) => (
              <FlowStep key={step.id} step={step} open={opened.has(step.id)} onToggle={() => toggle(step.id)} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** The left "what step are we at" rail — a connected vertical stepper: numbered dots joined by a
 *  spine, sticky, click-to-jump, highlighting the step currently in view. */
function StepRail({ steps, active, onPick }: { steps: FlowStepDef[]; active: string; onPick: (id: string) => void }) {
  const activeIndex = steps.findIndex((s) => s.id === active);
  return (
    <nav
      aria-label="Steps"
      className="sticky top-6 hidden h-fit w-44 shrink-0 flex-col md:flex"
    >
      {steps.map((step, i) => {
        const on = step.id === active;
        const done = i < activeIndex;
        const last = i === steps.length - 1;
        return (
          <a
            key={step.id}
            href={`#${step.id}`}
            onClick={() => onPick(step.id)}
            aria-current={on ? "true" : undefined}
            className="group relative flex gap-3 rounded-md py-1 pl-1 pr-2 focus-visible:outline-none"
          >
            {/* The spine + numbered dot. The connector reaches from this dot to the next. */}
            <div className="relative flex w-7 shrink-0 flex-col items-center">
              {!last && (
                <span
                  aria-hidden="true"
                  className={cn(
                    "absolute left-1/2 top-7 h-[calc(100%-1.25rem)] w-px -translate-x-1/2",
                    done ? "bg-primary/40" : "bg-border",
                  )}
                />
              )}
              <span
                className={cn(
                  "z-10 flex h-7 w-7 items-center justify-center rounded-full border text-xs font-semibold transition-colors",
                  on
                    ? "border-primary bg-raised text-foreground"
                    : done
                      ? "border-border-strong bg-elevated text-foreground"
                      : "border-border bg-background text-muted-foreground group-hover:border-primary/40 group-hover:text-foreground",
                )}
              >
                {step.n > 0 ? step.n : <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />}
              </span>
            </div>
            <div className="min-w-0 flex-1 py-1">
              <span
                className={cn(
                  "flex flex-wrap items-baseline gap-x-1.5 text-sm transition-colors",
                  on
                    ? "font-medium text-foreground"
                    : "text-muted-foreground group-hover:text-foreground",
                )}
              >
                <span data-rail-label>{step.rail}</span>
                {step.count !== undefined && step.count > 0 && (
                  <span data-rail-count className="whitespace-nowrap text-xs text-muted-foreground">
                    {countLabel(step)}
                  </span>
                )}
              </span>
            </div>
          </a>
        );
      })}
    </nav>
  );
}

/** One stage of the flow: the answer (no `onToggle`), or a step that folds under its result. Its `id`
 *  anchors the rail's scroll-spy and jump links. */
function FlowStep({ step, open, onToggle }: { step: FlowStepDef; open: boolean; onToggle?: () => void }) {
  const bodyId = `${step.id}-body`;
  const result = step.result ?? (step.count !== undefined ? (step.count > 0 ? countLabel(step) : "none") : undefined);
  const heading = (
    <>
      <span>
        <span>{step.title}</span>
        {result ? ":" : ""}
      </span>
      {result && <span className="font-normal tabular-nums text-muted-foreground">{result}</span>}
      {step.problem && <span className="basis-full text-[13px] font-medium text-warning">{step.problem}</span>}
    </>
  );
  return (
    <section
      id={step.id}
      className="scroll-mt-6 p-4 data-[navigation-highlight=true]:ring-2 data-[navigation-highlight=true]:ring-inset data-[navigation-highlight=true]:ring-primary/50 target:ring-2 target:ring-inset target:ring-primary/40 sm:px-5"
    >
      <h2 tabIndex={-1} className="rounded-sm text-base font-semibold tracking-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {onToggle ? (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={bodyId}
            onClick={onToggle}
            className={cn("flex w-full items-start gap-2 rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring", coarseHitArea)}
          >
            <ChevronRight
              aria-hidden="true"
              className={cn("mt-1 h-4 w-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")}
            />
            <span className="flex min-w-0 flex-wrap gap-x-1.5">{heading}</span>
          </button>
        ) : (
          <span className="flex flex-wrap gap-x-1.5">{heading}</span>
        )}
      </h2>
      <div id={bodyId} hidden={!open} className="mt-3">
        {step.subtitle && <p className="mb-3 max-w-2xl text-sm leading-relaxed text-muted-foreground">{step.subtitle}</p>}
        {step.body}
      </div>
    </section>
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted-foreground">{children}</p>;
}

// ── A watchlist row: every saved title looked at, and what became of each ─────

function WatchlistTable({ titles }: { titles: TraceWatchlistTitle[] }) {
  if (titles.length === 0) {
    return <Muted>Nothing on their watchlist was a title for this library.</Muted>;
  }
  return (
    <FirstTen items={titles}>{(shown) => (
    <Table>
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead>Title</TableHead>
          <TableHead>Result</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {shown.map((title) => (
          <TableRow key={`${title.tmdb_id}:${title.media_type}`}>
            <TableCell className="font-medium">{title.title}</TableCell>
            <TableCell className={cn(title.result === "in_row" ? "text-success" : "text-muted-foreground")}>
              {requestResultLabel(title.result) || title.result}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
    )}</FirstTen>
  );
}

// ── A Your requests row: every request looked at, and what became of each ─────

/** Every request the row considered for this library, in the order the engine recorded them (the
 *  ones in the row first, newest landed first). Dates are day-only: "when did they ask" is a
 *  calendar question, and a time of day would dress an estimate up as a timestamp. */
function RequestsTable({
  requests,
  windowDays,
}: {
  requests: TraceRequest[];
  /** The row's `requests_window_days`, when known — names the window in a `too_old` verdict. */
  windowDays?: number;
}) {
  if (requests.length === 0) {
    return (
      <Muted>
        Nothing of theirs was found in Overseerr or by their tag, so there was
        nothing to put in the row.
      </Muted>
    );
  }
  return (
    <FirstTen items={requests}>{(shown) => (
    <Table>
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead>Title</TableHead>
          <TableHead>Asked for</TableHead>
          <TableHead>Landed</TableHead>
          <TableHead>Found in</TableHead>
          <TableHead>Result</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {shown.map((request) => (
          <TableRow key={`${request.tmdb_id}:${request.media_type}`}>
            <TableCell className="font-medium">{request.title || `TMDB id ${request.tmdb_id}`}</TableCell>
            {/* A date stays on one line: at phone width the table's own container scrolls, which
                reads better than "Sep / 16, / 2026" stacked three high. */}
            <TableCell className="whitespace-nowrap text-muted-foreground">
              {formatDate(request.asked_at, { dateOnly: true })}
            </TableCell>
            <TableCell className="whitespace-nowrap text-muted-foreground">
              {formatDate(request.landed_at, { dateOnly: true })}
            </TableCell>
            <TableCell className="text-muted-foreground">
              {requestFoundInLabel(request.found_in)}
            </TableCell>
            <TableCell
              className={cn(
                request.result === "in_row"
                  ? "text-success"
                  : "text-muted-foreground",
              )}
            >
              {requestResultLabel(request.result, windowDays) || request.result}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
    )}</FirstTen>
  );
}

// ── Stage 1: recent watches, newest first (the seeds we search from) ───────────

/** The per-seed block action.
 *
 *  Its own component so the mutation hook only mounts when a user id is actually available — the
 *  trace renders standalone in places that have no QueryClient, and a hook cannot be called
 *  conditionally. */
function BlockSeedButton({
  seed,
  userId,
}: {
  seed: TraceSeed;
  userId: number;
}) {
  const block = useBlockSeed(userId);
  const submit = () => block.mutate({
    tmdbId: seed.tmdb_id,
    title: seed.title,
    mediaType: seed.media === "show" ? "show" : "movie",
  });
  return (
    <div className="min-w-0 space-y-1">
      <Button
        variant="ghost"
        size="sm"
        className="h-6 px-1.5 text-xs text-muted-foreground"
        disabled={block.isPending || block.isSuccess}
        title={`Stop "${seed.title}" influencing this person's picks. It stays in their history.`}
        onClick={submit}
      >
        {block.isSuccess ? <Check className="h-3 w-3" aria-hidden /> : <Ban className="h-3 w-3" aria-hidden />}
        {block.isSuccess ? "Blocked" : block.isPending ? "Blocking…" : "Block title"}
      </Button>
      {block.isError && <MutationAlert error={block.error} fallback="Couldn’t block this title. Try again." onRetry={submit} retryDisabled={block.isPending} />}
    </div>
  );
}

/** Seeds in runs that share one recency label, newest first. The label heads its run once: a person
 *  who watched eight things on their latest day read "watched most recently" eight times. */
function seedGroups(seeds: TraceSeed[]): { label: string; seeds: TraceSeed[] }[] {
  const groups: { label: string; seeds: TraceSeed[] }[] = [];
  for (const seed of seeds) {
    const label = seedWhy(seed);
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.seeds.push(seed);
    else groups.push({ label, seeds: [seed] });
  }
  return groups;
}

/** The recent watches we search from — newest first, each tagged with how long ago. Seed weight is
 *  pure recency (frequency does not score), so there's no "influence" to rank: this is just the
 *  list, in recency order. A play-count bar or "watched N×" here would imply a weighting we don't
 *  apply. Seeds arrive already sorted newest-first, so their order IS the recency order. */
function SeedList({ seeds, userId }: { seeds: TraceSeed[]; userId?: number }) {
  // One toggle reveals the per-seed block buttons: eight identical "Block title" buttons made the
  // list read as a wall of actions when most visits only read it.
  const [editing, setEditing] = useState(false);
  return (
    <div className="space-y-3">
      {userId !== undefined && (
        <Button
          variant="ghost"
          size="sm"
          className="h-7 px-2 text-xs text-muted-foreground"
          aria-pressed={editing}
          onClick={() => setEditing((on) => !on)}
        >
          {editing ? "Done" : "Edit titles"}
        </Button>
      )}
      <FirstTen items={seeds}>{(shown) => seedGroups(shown).map((group, i) => (
        <div key={`${group.label}-${i}`} className="space-y-1.5">
          {group.label && (
            <p className="text-xs text-muted-foreground">{group.label}</p>
          )}
          <ol className="space-y-1.5">
            {group.seeds.map((s) => (
              <li
                key={`${s.media}-${s.tmdb_id}`}
                className="group flex flex-col gap-1 sm:flex-row sm:items-baseline sm:justify-between sm:gap-3"
              >
                <span className="min-w-0 break-words text-sm font-medium">{s.title}</span>
                {/* This is where a bad seed is actually noticed — the page that says "these are the
                    watches your picks came from". Blocking anywhere else means remembering a title and
                    going to find it. */}
                {userId !== undefined && editing && (
                  <BlockSeedButton seed={s} userId={userId} />
                )}
              </li>
            ))}
          </ol>
        </div>
      ))}</FirstTen>
    </div>
  );
}

/** Plex's 0..10 scale as the stars the person actually clicked. */
function stars(rating: number): string {
  return `${rating / 2}★`;
}

/** What their Plex ratings did to this run, in one sentence.
 *
 *  Always says something when the run recorded a policy, because the three ways ratings can do
 *  nothing — off, nothing rated low, an account whose ratings are all tool-written — are invisible in
 *  the outcome and only one of them means the feature is working. The distrusted case is the one this
 *  exists for: it is a silent no-op that otherwise reads exactly like a healthy run.
 */
function ratingsSummary(ratings: TraceRatings): string {
  if (!ratings.enabled)
    return "Plex ratings are off for this run.";
  if (!ratings.trusted)
    return "Plex ratings weren’t used: another tool is writing ratings on this account.";
  const line = stars(ratings.threshold ?? 0);
  if (ratings.rated === 0)
    return "Plex ratings are on, but they haven’t rated anything.";
  if (ratings.rated_human === 0)
    return `Plex ratings are on, but none of their ${plural(ratings.rated, "rating was", "ratings were")} typed in Plex, so none were counted.`;
  // A partly tool-written account stays "trusted" (the account-level check tolerates a fifth of them),
  // so the skipped values have to be owned up to rather than folded into a clean-sounding total.
  const uncounted = ratings.rated - ratings.rated_human;
  const skipped =
    uncounted === 1
      ? " One more rating looks tool-written and wasn’t counted."
      : uncounted > 1
        ? ` ${uncounted} more ratings look tool-written and weren’t counted.`
        : "";
  // Both counts are account-wide, while the badge list under this line is only what's visible in ONE
  // library's recent sample. The sentence names its own scope so the two never read as one number
  // disagreeing with itself — a movie rated out years ago is counted here and shown nowhere.
  if (ratings.blocked === 0)
    return `Plex ratings are on. Across everything they’ve watched, none of their ${plural(ratings.rated_human, "rating is", "ratings are")} ${line} or lower.${skipped}`;
  // "can't be used as seeds", not "stopped being seeds": most of these were never in the running.
  // Seeds come from the most recent watches, so a title rated low years ago is excluded from a set it
  // would never have reached — claiming it was removed would overstate what the run did.
  return `Plex ratings are on. Across everything they’ve watched, ${plural(ratings.blocked, "title")} they rated ${line} or lower ${ratings.blocked === 1 ? "isn’t" : "aren’t"} used to find picks.${skipped}`;
}

/** The rating policy this run used, plus the watches it actually kept out of the seed list.
 *
 *  `ratings` is absent on runs recorded before the policy was traced; those still show the badge list
 *  alone, exactly as they always did, rather than inventing a policy they never recorded.
 */
function RatedOutList({
  watched,
  ratings,
}: {
  watched: TraceWatch[];
  ratings?: TraceRatings;
}) {
  const ratedOut = watched.filter((w) => w.rating_blocked);
  if (!ratings && ratedOut.length === 0) return null;
  return (
    <div className="mt-3 space-y-1.5 border-t pt-3">
      {ratings && (
        <p className="text-xs text-muted-foreground">
          {ratingsSummary(ratings)}
        </p>
      )}
      {ratedOut.length > 0 && (
        <>
          {/* The sentence above counts their WHOLE history; these are only the ones visible in this
              library's recent sample, so it says "shown here" rather than repeating the number. */}
          <p className="text-xs text-muted-foreground">
            {ratings
              ? "Dropped, among the watches shown here:"
              : "Not used, because they rated these low in Plex:"}
          </p>
          <FirstTen items={ratedOut}>{(shown) => (
            <ul className="max-w-md space-y-0.5 text-sm">
              {shown.map((w, i) => (
                <li key={`${w.title}-${i}`} className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 break-words text-destructive-text">
                    {w.title}
                    {w.year ? ` (${w.year})` : ""}
                  </span>
                  {w.rating != null && <span className="shrink-0 tabular-nums text-muted-foreground">{stars(w.rating)}</span>}
                </li>
              ))}
            </ul>
          )}</FirstTen>
        </>
      )}
    </div>
  );
}

/** Raw recent-watch fallback: shown only when nothing resolved to a seed (so the merged step still
 *  has content). */
function WatchList({ watched }: { watched: TraceWatch[] }) {
  return (
    <FirstTen items={watched}>{(shown) => (
      <ul className="space-y-1.5">
        {shown.map((w, i) => (
          <li key={`${w.title}-${i}`} className="break-words text-sm font-medium">
            {w.title}
            {w.year ? ` (${w.year})` : ""}
          </li>
        ))}
      </ul>
    )}</FirstTen>
  );
}

/** "3 days ago", counted back from the run. Older runs recorded only `recency_days`, which counts
 *  from their newest watch, so they keep the label that number can honestly carry. Frequency
 *  ("watched N×") is deliberately absent: watch count does not score a seed (recency alone does), so
 *  surfacing it here would imply a weighting we don't apply. */
function seedWhy(s: TraceSeed): string {
  if (s.days_ago !== undefined) {
    if (s.days_ago === null) return "";
    if (s.days_ago === 0) return "today";
    if (s.days_ago === 1) return "yesterday";
    return `${s.days_ago} days ago`;
  }
  if (s.recency_days === undefined) return "";
  return s.recency_days <= 0
    ? "watched most recently"
    : `${plural(s.recency_days, "day")} ago`;
}

// ── Stage 3: sources, each title in and out ───────────────────────────────────

/** The search step: one block per place searched. */
function SourcesFlow({
  sources,
  web,
  discoverGenres,
}: {
  sources: TraceSource[];
  web: WebSearch[];
  discoverGenres: Record<string, string[]>;
}) {
  const branchCount = sources.length + (web.length > 0 ? 1 : 0);
  if (branchCount === 0)
    return <Muted>No candidate sources ran for this library.</Muted>;
  return (
    <div>
      <p className="text-sm font-medium">Searched {plural(branchCount, "place")}</p>
      <ul className="divide-y">
        {sources.map((src) => (
          <li key={src.source} className="py-3">
            <SourceCard src={src} discoverGenres={discoverGenres} />
          </li>
        ))}
        {web.length > 0 && (
          <li className="space-y-6 py-3">
            {web.map((search, i) => (
              <div key={i} className="space-y-2">
                {web.length > 1 && (
                  <p className="text-xs font-medium text-muted-foreground">
                    Search {i + 1} of {web.length}. Some of their rows here search separately.
                  </p>
                )}
                <WebSourceCard web={search.trace} source={search.source} />
              </div>
            ))}
          </li>
        )}
      </ul>
    </div>
  );
}

/**
 * "The genres they watch most — movies: Drama, Thriller." — as an English sentence.
 *
 * Joining the raw map would put a media-type TOKEN mid-sentence and a "none" answering a question
 * the sentence had just promised an answer to ("The genres they watch most: Movie — none."). Media
 * types with nothing to report are dropped rather than printed as "none", and when none of them has
 * anything the sentence says that instead of pretending to list something.
 */
function discoverGenreSentence(genres: Record<string, string[]>): string {
  const listed = Object.entries(genres).filter(([, gs]) => gs.length > 0);
  if (listed.length === 0) {
    return "No genre stands out in what they have watched here yet, so this source had nothing to narrow on.";
  }
  const parts = listed.map(
    ([media, gs]) =>
      `${MEDIA_IN_PROSE[media]?.titles ?? mediaGroupLabel(media)}: ${gs.join(", ")}`,
  );
  return `The genres they watch most: ${parts.join("; ")}.`;
}

function SourceCard({
  src,
  discoverGenres,
}: {
  src: TraceSource;
  discoverGenres: Record<string, string[]>;
}) {
  const failed = src.status === "failed";
  const unavailable = src.status === "unavailable";
  const queries = src.queries ?? [];
  const disp = src.disposition ?? {};
  const kept = disp.kept ?? 0;
  const droppedCount = Object.entries(disp)
    .filter(([fate]) => fate !== "kept")
    .reduce((n, [, c]) => n + c, 0);

  return (
    <div>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-1.5">
          <p className="text-sm font-medium">{sourceLabel(src.source)}</p>
          {failed ? (
            <p className="text-xs text-destructive-text">
              Couldn’t reach it{src.detail ? `: ${src.detail}` : ""}
            </p>
          ) : unavailable ? (
            <p className="text-xs text-destructive-text">{src.detail}</p>
          ) : (
            <>
              {/* Say plainly what we handed this source and what it gave back — the reported
                  confusion was "what does 40 · 4 kept · 4 dropped even mean". */}
              <p className="text-xs text-muted-foreground">
                {sourceRole(src.source, src.drawn_from)} It added{" "}
                {src.contributed.toLocaleString()} new title
                {src.contributed === 1 ? "" : "s"} to the pool.
              </p>
              <PartialFailure source={src} />
              {(kept > 0 || droppedCount > 0) && (
                <>
                  {/* The two numbers count DIFFERENT things, so the second line names its own
                      denominator. `contributed` is net-new after dedup;
                      kept/dropped covers everything this source returned, including titles another
                      source had already added. */}
                  <p className="text-xs text-muted-foreground">
                    Counting everything it returned, including titles another
                    source found first:
                  </p>
                  <p className="flex items-center gap-2 text-xs text-muted-foreground">
                    <span className="inline-flex items-center gap-1 text-success">
                      <Check className="h-3 w-3" aria-hidden="true" />
                      {kept.toLocaleString()} made the cut,
                    </span>
                    <span>{droppedCount.toLocaleString()} dropped (see below)</span>
                  </p>
                </>
              )}
            </>
          )}
        </div>
        {(failed || unavailable) && (
          <span className="shrink-0 text-[13px] font-medium text-destructive-text">{failed ? "Failed" : src.source === "library_similar" ? "Not used" : "Not set up"}</span>
        )}
      </div>

      {src.source === "tmdb_discover" &&
        Object.keys(discoverGenres).length > 0 && (
          <p className="mt-2 text-xs text-muted-foreground">
            {discoverGenreSentence(discoverGenres)}
          </p>
        )}

      {queries.length > 0 && (
        <details className="group mt-2">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="h-3.5 w-3.5 transition-transform group-open:rotate-90"
              aria-hidden="true"
            />
            Follow it title by title
          </summary>
          <ul className="space-y-3 pb-1 pt-2">
            {queries.map((q, i) => (
              <SeedQueryRow
                key={`${q.seed}-${i}`}
                query={q}
                source={src.source}
              />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function SeedQueryRow({
  query,
  source,
}: {
  query: TraceSeedQuery;
  source?: string;
}) {
  // tmdb_discover queries by GENRE, not by a watched title — so it reads "In their genres · Crime,
  // Comedy" rather than "Searched from <a title>". The season source searches nothing at all: it is the
  // season's own list, and an AI row's theme source reads the same way. Every other source is seeded
  // from a watch.
  const isGenre = source === "tmdb_discover";
  const isSeason = source === "season" || source === "theme";
  return (
    <li className="text-sm">
      <div className="flex items-center gap-1.5">
        <Search
          className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
          aria-hidden="true"
        />
        <span className="text-muted-foreground">
          {isGenre ? "In their genres" : isSeason ? "From" : "Searched from"}
        </span>
        <span className="font-medium">{query.seed}</span>
        <span className="shrink-0 text-xs text-muted-foreground">{mediaLabel(query.media)}</span>
      </div>
      {query.returned.length > 0 ? (
        <ReturnList
          returned={query.returned}
          total={query.total}
          media={query.media}
        />
      ) : (
        <p className="mt-0.5 pl-5 text-xs text-muted-foreground">
          nothing returned
        </p>
      )}
    </li>
  );
}

const _RETURN_PREVIEW = 6; // titles shown before "show the rest" — enough to read the mix at a glance

/** A source's returned titles: a short preview, an expander for the rest of what was recorded, and —
 *  only when the source genuinely returned more than we recorded — an honest "+N more not recorded"
 *  tail. The old dead "+N more not shown" line conflated "collapsed, click to see" with "beyond the
 *  recording cap"; this separates them so nothing that WAS recorded is hidden behind an unclickable line. */
function ReturnList({
  returned,
  total,
  media,
}: {
  returned: TraceReturn[];
  total: number;
  media: string;
}) {
  const preview = returned.slice(0, _RETURN_PREVIEW);
  const rest = returned.slice(_RETURN_PREVIEW);
  const beyondCap = Math.max(0, total - returned.length);
  return (
    <ul className="mt-1.5 space-y-1 pl-5">
      {preview.map((r, i) => (
        <ReturnRow key={`${r.tmdb_id}-${i}`} ret={r} media={media} />
      ))}
      {rest.length > 0 && (
        <li>
          <details className="group">
            <summary className={cn("flex cursor-pointer list-none items-center gap-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden", coarseHitArea)}>
              <ChevronRight
                className="h-3 w-3 transition-transform group-open:rotate-90"
                aria-hidden="true"
              />
              Show {rest.length.toLocaleString()} more
            </summary>
            <ul className="mt-1 space-y-1">
              {rest.map((r, i) => (
                <ReturnRow key={`${r.tmdb_id}-${i}`} ret={r} media={media} />
              ))}
            </ul>
          </details>
        </li>
      )}
      {beyondCap > 0 && (
        <li className="text-xs text-muted-foreground/70">
          +{beyondCap.toLocaleString()} more returned (not recorded in the
          trace)
        </li>
      )}
    </ul>
  );
}

function ReturnRow({ ret, media }: { ret: TraceReturn; media: string }) {
  const kept = ret.fate === "kept";
  // A title we couldn't show because no library held it may still have been requested from
  // Sonarr/Radarr — overlay that outcome so the drop reads "→ requested from Radarr", not a dead end.
  const request = useRequestOutcome(ret.tmdb_id, media);
  const showRequest =
    ret.fate === "not_in_your_libraries" && request !== undefined;
  return (
    <li className="flex items-center gap-2 text-xs">
      {ret.fate === undefined ? (
        <span className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      ) : kept ? (
        <Check
          className="h-3.5 w-3.5 shrink-0 text-success"
          aria-hidden="true"
        />
      ) : (
        <X
          className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
          aria-hidden="true"
        />
      )}
      <span
        className={cn(
          "truncate",
          !kept && ret.fate !== undefined && "text-muted-foreground",
        )}
      >
        {ret.title}
        {/* The numbers the verdict was reached on. A fate alone says a title lost; these say why it
            lost — which is the question "it picked a 2003 film over a 2024 one" is really asking. */}
        {ret.year != null && (
          <span className="ml-1 text-muted-foreground tabular-nums">
            ({ret.year})
          </span>
        )}
      </span>
      {ret.rating != null && ret.rating > 0 && (
        <span className="shrink-0 tabular-nums text-muted-foreground/80">
          {ret.rating.toFixed(1)}
        </span>
      )}
      {/* Omitted at 1: "×1.0" is not information, it is the absence of it. */}
      {ret.age_weight != null && ret.age_weight < 1 && (
        <span
          className="shrink-0 tabular-nums text-muted-foreground/80"
          title={`Release date weighting scaled this title's score to ${Math.round(
            ret.age_weight * 100,
          )}% of an equivalent title from this year.`}
        >
          age ×{ret.age_weight.toFixed(2)}
        </span>
      )}
      {ret.age_weight != null && ret.age_weight > 1 && (
        <span
          className="shrink-0 tabular-nums text-muted-foreground/80"
          title={`Leaning older raised this title's score to ${Math.round(
            ret.age_weight * 100,
          )}% of an equivalent title from this year.`}
        >
          +{Math.round((ret.age_weight - 1) * 100)}% for age
        </span>
      )}
      {ret.fate !== undefined && !kept && (
        <span className="shrink-0 text-muted-foreground/80">
          {fateLabel(ret.fate)}
        </span>
      )}
      {showRequest && request && (
        <span className="shrink-0 text-muted-foreground/80" aria-hidden="true">
          →
        </span>
      )}
      {showRequest && request && <RequestOutcomeTag request={request} />}
    </li>
  );
}

/** The "→ requested from Radarr" tail on a not-in-your-libraries drop. Says what actually happened:
 *  sent = the request went to Sonarr/Radarr; pending = it's queued for the owner to approve;
 *  rejected = the owner dismissed it. `excluded` titles are flagged (approving is a no-op until the
 *  owner clears the arr's import-exclusion list). */
function RequestOutcomeTag({ request }: { request: TraceRequestOutcome }) {
  if (request.status === "sent") {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 text-success">
        <Check className="h-3 w-3" aria-hidden="true" />
        requested from Sonarr/Radarr
      </span>
    );
  }
  if (request.status === "pending") {
    return (
      <span className="inline-flex shrink-0 items-center gap-1 text-muted-foreground">
        <Clock className="h-3 w-3" aria-hidden="true" />
        {request.excluded
          ? "queued, but on the arr’s exclusion list"
          : "queued for your approval"}
      </span>
    );
  }
  return (
    <span className="shrink-0 text-muted-foreground/80">
      you dismissed this request
    </span>
  );
}

/** A source that still answered but lost something: some lookups, or all of them for one of the
 *  library's rows while another's worked. */
function PartialFailure({ source }: { source: TraceSource | null }) {
  if (source?.status !== "ok" || !source.detail) return null;
  return <p className="text-xs text-warning">Part of this search failed: {source.detail}</p>;
}

/** The AI web-search branch. This is a TWO-step source and the UI must say so, because the two
 *  steps look alike but aren't: (A) real web searches run — one per seed, via Exa and/or the model's
 *  own built-in search — and (B) the AI then READS all those results and proposes titles to watch.
 *  So the many search queries are NOT the one prompt at the bottom: the queries are step A (Exa), the
 *  prompt is step B (what the model was handed). Conflating them was the reported confusion. */
function WebSourceCard({
  web,
  source,
}: {
  web: TraceWeb | null;
  source: TraceSource | null;
}) {
  const proposed = [
    ...new Set([...(web?.native_proposed ?? []), ...(web?.proposed ?? [])]),
  ];
  const resolved = new Set(web?.resolved ?? []);
  const unresolved = new Set(web?.unresolved ?? []);
  const searches = web?.searches ?? [];
  const failedSeeds = web?.failed_seeds ?? [];
  const failed = source?.status === "failed";
  const unavailable = source?.status === "unavailable";
  // Each resolved proposal's fate (kept into the row, or why it fell out), keyed by the same label the
  // `proposed` list uses. Absent on legacy runs — then we fall back to the plain resolved/dropped read.
  const fateByTitle = new Map(
    (web?.proposals ?? []).map((p) => [p.title, p.fate]),
  );
  const kept =
    [...fateByTitle.values()].filter((f) => f === "kept").length ||
    (source?.disposition?.kept ?? 0);
  const mech = webMechanism(
    web?.mode ?? "",
    searches.length > 0,
    web?.provider,
  );
  // A title many people watched is searched once and reused from a shared cache for the rest, so
  // surface how many searches were new vs cached.
  const cachedCount = searches.filter((s) => s.cached).length;
  const freshCount = searches.length - cachedCount;

  return (
    <div>
      <div className="flex items-start gap-2">
        <Globe
          className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground"
          aria-hidden="true"
        />
        <div className="min-w-0 flex-1 space-y-1">
          <p className="text-sm font-medium">{sourceLabel("llm_web")}</p>
          {unavailable ? (
            <p className="text-xs text-destructive-text">{source?.detail}</p>
          ) : (
            <p className="text-xs text-muted-foreground">
              {mech}
              {source
                ? ` It added ${source.contributed.toLocaleString()} title${source.contributed === 1 ? "" : "s"} to the pool.`
                : ""}
            </p>
          )}
        </div>
        {(failed || unavailable) && (
          <span className="shrink-0 text-[13px] font-medium text-destructive-text">{failed ? "Failed" : "Not set up"}</span>
        )}
      </div>

      {failed && source?.detail && (
        <p className="mt-2 text-xs text-destructive-text">
          Couldn’t reach it: {source.detail}
        </p>
      )}
      <PartialFailure source={source} />

      <div className="mt-3 space-y-4">
        {searches.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-xs font-medium">
              <span className="mr-1.5 rounded bg-muted px-1.5 py-0.5 font-semibold tabular-nums">
                Step 1
              </span>
              Web searches, one per title watched
            </p>
            <p className="text-xs text-muted-foreground">
              {freshCount > 0 && cachedCount > 0
                ? `${plural(searches.length, "search", "searches")}: ${freshCount} new, ${cachedCount} reused from an earlier run’s cache.`
                : cachedCount > 0
                  ? `${plural(searches.length, "search", "searches")}, all reused from an earlier run’s cache.`
                  : `${plural(searches.length, "search", "searches")}, all new this run.`}
            </p>
            {web?.shares && (
              <p className="text-xs text-muted-foreground">
                Picks asked for: {web.shares.recent} recent, {web.shares.favourite} favourites, {web.shares.older}{" "}
                older
              </p>
            )}
            <FirstTen items={searches}>{(shown) => (
            <ul className="space-y-1.5">
              {shown.map((s, i) => (
                <li key={i} className="text-sm">
                  <div className="flex items-start gap-2">
                    <Search
                      className="mt-[3px] h-3.5 w-3.5 shrink-0 text-muted-foreground"
                      aria-hidden="true"
                    />
                    <span className="min-w-0">
                      <span className="italic">“{s.query}”</span>
                      {(s.kind === "favourite" || s.kind === "older") && (
                        <span className="ml-2 whitespace-nowrap text-xs text-muted-foreground">{s.kind}</span>
                      )}
                      {s.cached && (
                        <span className="ml-2 whitespace-nowrap text-xs text-muted-foreground">reused an earlier search</span>
                      )}
                    </span>
                  </div>
                  {s.returned.length > 0 && (
                    <span className="mt-0.5 block pl-5 text-xs text-muted-foreground">
                      Turned up: {s.returned.join(", ")}
                    </span>
                  )}
                </li>
              ))}
            </ul>
            )}</FirstTen>
          </div>
        )}

        {failedSeeds.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {plural(failedSeeds.length, "search failed and was skipped", "searches failed and were skipped")}
            , so the web had less to go on: {failedSeeds.join(", ")}. They are
            tried again on the next run.
          </p>
        )}

        {web?.hint && (
          <p className="text-xs text-warning">{web.hint}</p>
        )}

        {proposed.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-xs font-medium">
              {searches.length > 0 && (
                <span className="mr-1.5 rounded bg-muted px-1.5 py-0.5 font-semibold tabular-nums">
                  Step 2
                </span>
              )}
              {web?.unpicked ? "Titles straight from the web search" : "Titles the AI then suggested"}
              <span className="ml-1 font-normal text-muted-foreground">
                (a check made this library&rsquo;s shortlist; the rest show why
                they didn&rsquo;t)
              </span>
            </p>
            <FirstTen items={proposed}>{(shown) => (
              <ul className="divide-y text-sm">
                {shown.map((title, i) => {
                  // No TMDB match at all (a likely hallucination): struck through, no fate to show.
                  const hallucinated = unresolved.has(title) && !resolved.has(title);
                  // Resolved to a real title: its fate says whether it made the row or why it fell out.
                  const fate = fateByTitle.get(title);
                  const kept = fate === "kept";
                  return (
                    <li key={`${title}-${i}`} className="flex flex-wrap items-baseline justify-between gap-x-3 py-1">
                      <span
                        className={cn(
                          "inline-flex min-w-0 items-center gap-1 break-words",
                          hallucinated && "text-muted-foreground line-through",
                          !kept && !hallucinated && "text-muted-foreground",
                        )}
                      >
                        {kept && <Check className="h-3 w-3 shrink-0 text-success" aria-hidden="true" />}
                        {title}
                      </span>
                      {!kept && !hallucinated && fate && <span className="text-xs text-muted-foreground">{fateLabel(fate)}</span>}
                    </li>
                  );
                })}
              </ul>
            )}</FirstTen>
            {kept > 0 && (
              <p className="text-xs text-muted-foreground">
                {kept} of these made this library’s shortlist.
              </p>
            )}
          </div>
        )}

        {web?.rag_user && (
          <details className="group text-sm">
            <summary className="flex cursor-pointer list-none items-center gap-1.5 font-medium text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
              <ChevronRight
                aria-hidden="true"
                className="h-3.5 w-3.5 shrink-0 transition-transform group-open:rotate-90"
              />
              {searches.length > 0
                ? "See the prompt the AI got in step 2"
                : "See the prompt the AI was given"}
            </summary>
            {web.rag_system && (
              <pre className="mt-3 whitespace-pre-wrap rounded bg-background/70 p-3 font-mono text-xs leading-relaxed">
                {web.rag_system}
              </pre>
            )}
            <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded bg-background/70 p-3 font-mono text-xs leading-relaxed">
              {web.rag_user}
            </pre>
          </details>
        )}
      </div>
    </div>
  );
}

// ── Stage 3.5: how the shortlist was ordered ──────────────────────────────────

/** Plain-English explanation of the ranking — the step that explains the order. There is no AI in the
 *  ordering (the model is used only to FIND titles); it's `ranking.score` + two fair-share passes, so
 *  this says exactly that and grounds it in this library's RANKED rows: how many sources and how many
 *  different watched titles fed the row, which is what the fair-share passes actually produce. */
function RankingExplainer({ delivered, sharedRow }: { delivered: RunLibraryBreakdown[]; sharedRow: boolean }) {
  return (
    <div className="space-y-4 text-sm">
      <p className="text-muted-foreground">
        {sharedRow
          ? "Titles are ordered by how many people watched them. Titles level on that are ordered by name."
          : "Each title is scored on how recently they watched what suggested it, how closely it matches, and its rating. The best-scoring title leads. After that each source and each title they watched takes a fair turn, so one heavily-watched favourite can’t take over the row."}
      </p>
      {delivered.map((b) => (
        <OrderingEvidence key={`${b.row_slug}:${b.library_key}`} entry={b} sharedRow={sharedRow} />
      ))}
      <p className="text-xs text-muted-foreground/80">
        Code decides this order. AI plays no part.
      </p>
    </div>
  );
}

/** The rank list with both rotations marked — the paragraph above claims each source and each
 *  watched title gets a turn, and this is where you can watch it happen. Without it the claim an
 *  owner most wants checked ("one favourite can't swallow the row") had to be taken on trust. */
function OrderingEvidence({ entry, sharedRow }: { entry: RunLibraryBreakdown; sharedRow: boolean }) {
  // ONE row's ranking. Every row ranks from 1 independently, so flattening a library's breakdown
  // entries together produced 1,1,2,2 — duplicate React keys, and an "order" that never existed
  // presented as the evidence for the fairness paragraph above it.
  const rows = orderingRows(entry.picks);
  if (rows.length === 0) return null;
  // Counted from THIS row. The fair-share passes run per row, so a library fed by two rows of 10
  // was claiming "In this row, 20 picks" — a number no row produced — over two correct lists of 10.
  const sources = new Set<string>();
  for (const p of entry.picks)
    for (const src of p.sources ?? []) sources.add(src);
  // A rewatch pick is its own seed, so counting those would call every one of them a separate taste.
  const seedTitles = new Set(
    entry.picks
      .filter((p) => !p.sources?.includes("history"))
      .map((p) => p.seed_title)
      .filter((t): t is string => Boolean(t)),
  );
  return (
    <details className="group border-t pt-3">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 text-sm font-medium [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90"
        />
        The order it produced for {entry.row_title} ({plural(rows.length, "pick")})
      </summary>
      {/* A shared row's picks record no source and no watched title, so there is nothing to count. */}
      {!sharedRow && (
        <p className="mt-2 pl-5 text-xs text-muted-foreground">
          {rows.length === 1 ? "This pick" : `These ${rows.length} picks`} came from{" "}
          <span className="font-medium text-foreground">{plural(sources.size, "source")}</span> and{" "}
          <span className="font-medium text-foreground">{plural(seedTitles.size, "different title")} they watched</span>.
        </p>
      )}
      <div className="pl-5">
      <FirstTen items={rows}>{(shown) => (
      <ol className="mt-2 space-y-0.5">
        {shown.map(({ pick, newSource, newSeed }) => (
          <li
            key={pick.rank}
            className="flex flex-wrap items-baseline gap-x-2 text-xs"
          >
            <span className="w-5 shrink-0 text-right tabular-nums text-muted-foreground">
              {pick.rank}
            </span>
            <span>{pick.title}</span>
            {pick.affinity != null && (
              <span className="tabular-nums text-muted-foreground">
                match {pick.affinity.toFixed(2)}
              </span>
            )}
            {/* The rotations, marked only where they CHANGE — that is the fairness pass itself. */}
            {(pick.sources ?? [])[0] && (
              <span
                className={cn(
                  newSource ? "text-primary/80" : "text-muted-foreground/60",
                )}
              >
                {newSource ? "→ " : ""}
                {sourceLabel((pick.sources ?? [])[0] ?? "")}
              </span>
            )}
            {pick.seed_title && (
              <span
                className={cn(
                  newSeed ? "text-primary/80" : "text-muted-foreground/60",
                )}
              >
                {newSeed ? "→ " : ""}
                {pick.seed_title}
              </span>
            )}
          </li>
        ))}
      </ol>
      )}</FirstTen>
      </div>
    </details>
  );
}

// ── Stage 4: delivered picks, with reasons ────────────────────────────────────

function DeliveredList({
  delivered,
  exclusionsSkipped = [],
}: {
  delivered: RunLibraryBreakdown[];
  exclusionsSkipped?: string[];
}) {
  return (
    <div className="space-y-4">
      {delivered.map((b, i) => (
        <div key={`${b.row_slug}-${i}`} className="space-y-2">
          {delivered.length > 1 && (
            <p className="text-sm font-medium">{b.row_title}</p>
          )}
          {exclusionsSkipped.includes(b.row_slug) && (
            <p className="text-sm text-muted-foreground">{EXCLUSIONS_SKIPPED_NOTE}</p>
          )}
          <FirstTen items={b.picks}>{(shown) => (
            <ol className="divide-y border-t">
              {shown.map((p) => (
                <DeliveredPick key={p.rank} pick={p} />
              ))}
            </ol>
          )}</FirstTen>
        </div>
      ))}
    </div>
  );
}

function DeliveredPick({ pick }: { pick: Pick }) {
  const prov = provenanceLabel(pick);
  return (
    <li className="flex items-start gap-3 py-3 text-sm">
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-elevated text-xs font-semibold tabular-nums text-muted-foreground ring-1 ring-inset ring-border-strong">
        {pick.rank}
      </span>
      <div className="min-w-0 flex-1 space-y-0.5">
        <p className="font-medium leading-tight">{pick.title}</p>
        {pick.reason && <p className="text-muted-foreground">{pick.reason}</p>}
        {prov && (
          <p className="truncate text-xs text-muted-foreground/80">{prov}</p>
        )}
      </div>
    </li>
  );
}
