import { ChevronDown, ChevronRight, Trash2 } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";

import { WHY_GAVE_UP } from "@/components/dashboard/why-gave-up";
import { panelRowClass, ReportPanel } from "@/components/dashboard/report-panel";
import { MutationAlert } from "@/components/mutation-alert";
import { QueryBoundary } from "@/components/query-boundary";
import { TitlePoster } from "@/components/title-poster";
import { UserAvatar } from "@/components/user-avatar";
import { Why } from "@/components/why";
import { Segmented } from "@/components/fields/segmented";
import { Button } from "@/components/ui/button";
import { ReportSkeleton } from "@/components/dashboard/report-skeleton";
import { nextRowRun } from "@/lib/dashboard-status";
import { formatDate, timeAgo, timeUntil, bucketLabel, plural } from "@/lib/format";
import {
  useClearDeletedRows,
  useDeletedRows,
  usePrefetchReports,
  useReport,
  useSchedule,
  useSettings,
  useSyncWatched,
  useUsers,
} from "@/lib/queries";
import type { EffectivenessReport, ReportWindow } from "@/lib/types";
import { scrollStrip, useScrollStrip } from "@/lib/hooks/use-scroll-strip";
import { cn } from "@/lib/utils";
import { dayTime, longDateTime } from "@/lib/when";
import { personName } from "@/lib/people/user-names";
import { userState } from "@/lib/people/user-state";
import { coarseHitArea } from "@/lib/hit-area";

const WINDOW_OPTIONS: { value: ReportWindow; label: string }[] = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "all", label: "All time" },
];
const ALL_WINDOWS = WINDOW_OPTIONS.map((option) => option.value);

const quietLink =
  "rounded-sm text-[13px] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

const WINDOW_PHRASE: Record<ReportWindow, string> = {
  "7": "the last 7 days",
  "30": "the last 30 days",
  "90": "the last 90 days",
  all: "all time",
};

/** The phrase on its own, as a caption: "Last 7 days". */
const windowCaption = (window: ReportWindow) => {
  const phrase = WINDOW_PHRASE[window].replace(/^the /, "");
  return phrase.charAt(0).toUpperCase() + phrase.slice(1);
};

/**
 * The manual "Sync now" control, on its own.
 *
 * Split out of a line that also printed when the sync last ran: that fact now lives in the verdict
 * card's status row beside the other health facts, and printing it twice on one screen was the kind
 * of duplication that later disagrees with itself.
 */
function WatchSyncButton() {
  const syncNow = useSyncWatched();
  // Disabled only while the request is actually in flight, so the button can be pressed again after
  // a finished sync, and a failure reads differently from a success.
  const label = syncNow.isPending
    ? "Syncing…"
    : syncNow.isError
      ? "Try again"
      : "Sync now";
  return (
    <>
      <button
        type="button"
        onClick={() => syncNow.mutate()}
        disabled={syncNow.isPending}
        className={cn("disabled:opacity-60", quietLink, coarseHitArea)}
      >
        {label}
      </button>
      {syncNow.isError && (
        <span role="alert" className="block text-[13px] font-normal text-destructive-text">
          Couldn’t start the sync. Try again.
        </span>
      )}
    </>
  );
}

/** One cell of the Impact strip: what it is, the figure, and the lines under it. The three are rows of the strip's
 *  own grid, so the figures stay level when one label wraps. */
function Stat({ label, children, sub }: { label: string; children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="row-span-3 grid min-w-0 grid-rows-subgrid gap-0 bg-card px-4 py-3">
      <p className="text-xs font-semibold uppercase tracking-wider text-faint-foreground">{label}</p>
      <div className="mt-1 text-2xl font-semibold leading-tight tabular-nums">{children}</div>
      {sub && <div className="mt-0.5 space-y-0.5 text-[13px] leading-snug text-muted-foreground">{sub}</div>}
    </div>
  );
}

/** The quieter half of a figure: "of 4", "days". */
function Small({ children }: { children: ReactNode }) {
  return <span className="text-[13px] font-normal text-muted-foreground">{children}</span>;
}

/**
 * The watch sync in one line, for the Impact header: the live listener's state and a manual sync.
 *
 * The LIVE listener is what it reports, because it is the ONLY source of a partial watch — Plex's
 * flag cannot see one — so while it is down the page quietly stops learning how far anyone gets.
 * When the last scheduled sync ran is one hover away.
 */
function WatchSyncLine({ sync }: { sync: EffectivenessReport["watch_sync"] }) {
  const healthy = !sync.live_down_since && Boolean(sync.live_since);
  return (
    <span
      className="inline-flex flex-wrap items-center gap-x-1.5 text-[13px] text-muted-foreground"
      title={sync.last ? `Last synced ${timeAgo(sync.last)}` : "Not synced yet"}
    >
      {!healthy && (
        <span className={sync.live_down_since ? "text-destructive-text" : undefined}>
          Watch sync: {sync.live_down_since ? `live tracking down ${timeAgo(sync.live_down_since)}` : "not started"}
        </span>
      )}
      <WatchSyncButton />
    </span>
  );
}

/**
 * Is it working? — four facts in one strip under the Impact header.
 *
 * The last run's health is the status strip's job above, and the watch sync is in this panel's
 * header, so neither repeats here.
 */
function Verdict({
  overall,
  coverage,
  reportWindow,
}: {
  overall: EffectivenessReport["overall"];
  coverage: EffectivenessReport["coverage"];
  reportWindow: ReportWindow;
}) {
  const gaveUp = overall.dropped + overall.bounced;
  // Same person-titles and window as `watched`: gave-up titles are by construction watched and never
  // finished (`resolve_outcomes`), so the three never overlap. Clamped in case a sync lands between reads.
  const stillGoing = Math.max(0, overall.watched - overall.finished - gaveUp);
  const daysToWatch = overall.median_days_to_watch;
  return (
    // Test ids, not class names: the e2e suite reads these figures by id, so a styling change can
    // never silently break what it measures. `gap-px` on `bg-border` draws the hairlines.
    <div className="grid grid-cols-2 gap-px bg-border lg:grid-cols-4">
      <Stat
        label="Watched from rows"
        sub={
          // A share of what people WATCHED, never of what was delivered: most titles in a row are never opened,
          // so that number is large, grows with the server and says nothing about the picks.
          <>
            {overall.viewing_share.watched > 0 && (
              <p>{sharePercent(overall.viewing_share)} of all titles watched</p>
            )}
            {reportWindow !== "all" && (
              <p>
                <Delta value={overall.watched_delta} reportWindow={reportWindow} />
              </p>
            )}
          </>
        }
      >
        <span data-testid="verdict-watched">{overall.watched.toLocaleString()}</span>
      </Stat>

      <Stat
        label="Finished"
        sub={
          // Only when there is one. A dashboard that says "0 gave up" every day teaches you to stop
          // reading the line that matters on the day it is not zero.
          gaveUp > 0 ? (
            <p>
              <span className="font-medium text-destructive-text tabular-nums">{gaveUp.toLocaleString()}</span> gave
              up part-way{stillGoing > 0 && `, ${stillGoing.toLocaleString()} still going`}
              {/* A click-to-open control: hover-only does not exist on a phone. */}
              <Why text={WHY_GAVE_UP} />
            </p>
          ) : stillGoing > 0 ? (
            `${stillGoing} still going`
          ) : undefined
        }
      >
        <span data-testid="verdict-finished">{overall.finished}</span>
      </Stat>

      <Stat label="People watching from rows">
        <span data-testid="verdict-reach">
          {coverage.users_watched} <Small>of {coverage.users_enabled}</Small>
        </span>
      </Stat>

      <Stat label="Typical time to watch" sub={daysToWatch !== null ? "after joining their row" : undefined}>
        <span data-testid="verdict-time">
          {daysToWatch === null ? (
            "\u2014"
          ) : daysToWatch < 1 ? (
            <>
              Under 1 <Small>day</Small>
            </>
          ) : (
            <>
              {Math.round(daysToWatch)} <Small>{Math.round(daysToWatch) === 1 ? "day" : "days"}</Small>
            </>
          )}
        </span>
      </Stat>
    </div>
  );
}

/**
 * "33%", or "Under 1%" when there is some but it rounds to none. From the counts: `rate` arrives rounded, and
 * rounding it again turns 33.48% into 34%.
 */
function sharePercent({ from_rows, watched }: EffectivenessReport["overall"]["viewing_share"]): string {
  const percent = Math.round((from_rows / watched) * 100);
  return percent === 0 && from_rows > 0 ? "Under 1%" : `${percent}%`;
}

/** Change in watches vs the previous equal period, as a hint line. There is no previous period for "all time". */
function Delta({ value, reportWindow }: { value: number | null; reportWindow: Exclude<ReportWindow, "all"> }) {
  // Null means the server found no previous period worth comparing against — it reached back past
  // the first pick Shortlist ever delivered, so the comparison would be against an uninstalled app.
  // Saying "vs previous 30 days" there is a dangling comparison; saying nothing hides why the arrow
  // is missing on a server that is simply too new.
  if (value === null) return <>no earlier period yet</>;
  const previous = `the ${WINDOW_PHRASE[reportWindow].replace("the last ", "")} before`;
  if (value === 0) return <>no change on {previous}</>;
  const up = value > 0;
  return (
    <span className={up ? "text-success" : undefined}>
      {up ? "+" : "−"}
      {Math.abs(value).toLocaleString()} watched on {previous}
    </span>
  );
}

/**
 * A tiny watches-per-day, week or month bar chart — no library, just normalized divs.
 *
 * The count is not a native `title` on the BAR: a quiet bar is a ~3px sliver glued to the bottom
 * of an 80px box, so most of each column would hit nothing, and even a direct hit needs a second of
 * stillness to pay out. Each bar has a full-height column that reports into a readout line under the
 * chart, and the two ends of the axis are labelled — unnamed bars say nothing about *when*.
 */
function Trend({
  trend,
  unit,
  reportWindow,
}: {
  trend: EffectivenessReport["trend"];
  unit: EffectivenessReport["trend_unit"];
  reportWindow: ReportWindow;
}) {
  // Which bar the pointer is over; null falls back to the latest, so the readout says
  // something useful on a touch screen, where there is no hover at all.
  const [hovered, setHovered] = useState<string | null>(null);
  const max = Math.max(1, ...trend.map((t) => t.watched));
  const first = trend[0];
  const last = trend[trend.length - 1];
  if (!first || !last || trend.every((bar) => bar.watched === 0))
    return (
      <p className="text-sm text-muted-foreground">
        {reportWindow === "all" ? "No watches yet." : `No watches in ${WINDOW_PHRASE[reportWindow]}.`}
      </p>
    );
  const total = trend.reduce((s, t) => s + t.watched, 0);
  const prefix = { day: "on", week: "in the week of", month: "in" }[unit];
  const when = (start: string) => `${prefix} ${bucketLabel(start, unit)}`;
  // Under three bars (a new install) is too few to read as a chart: give the total and say since when.
  if (trend.length < 3)
    return (
      <div className="flex h-20 flex-col items-center justify-center gap-1">
        <p className="text-2xl font-semibold tabular-nums">{total}</p>
        <p className="text-xs text-muted-foreground">
          {trend.length === 1
            ? `watched ${when(first.start)}`
            : `watched since ${unit === "week" ? "the week of " : ""}${bucketLabel(first.start, unit)}`}
        </p>
      </div>
    );
  const shown = trend.find((t) => t.start === hovered) ?? last;

  return (
    <div className="space-y-1.5">
      {/* The chart is aria-hidden (hover reaches a mouse and nothing else), so a screen reader gets
          NOTHING from it without a text alternative — this is that alternative. */}
      <p className="sr-only">
        {total} watched across the last {trend.length} {unit}s, of which{" "}
        {trend.reduce((s, t) => s + t.finished, 0)} were finished. From{" "}
        {first.watched} {when(first.start)} to {last.watched} {when(last.start)}.
      </p>

      {/* The readout the hover feeds. Not a live region: the sr-only line above already carries the
          whole series, and announcing a new bar on every pixel of mouse travel is noise. With
          nothing hovered it names the latest bar, so it still says something on a touch screen —
          where there is no hover to give at all. */}
      <p
        aria-hidden="true"
        className="flex flex-wrap items-baseline gap-x-1.5 text-xs text-muted-foreground"
      >
        <span className="font-medium tabular-nums text-foreground">
          {shown.watched}
        </span>
        <span>
          {`watched ${when(shown.start)}, ${shown.finished} finished`}
          {shown.watched > shown.finished &&
            `, ${shown.watched - shown.finished} still going`}
        </span>
      </p>
      <SplitLegend />

      <div
        // Up to a year of weekly bars has to fit a phone, so many bars sit closer together.
        className={cn("flex h-40 items-stretch", trend.length > 31 ? "gap-px" : "gap-1")}
        aria-hidden="true"
        onMouseLeave={() => setHovered(null)}
      >
        {trend.map((t) => {
          // The floor applies to the COLUMN, then the two segments split it proportionally —
          // flooring each segment instead would draw a 4% "finished" block for a week that
          // finished nothing, which is a lie about the data at the exact size hardest to notice.
          const columnPct = Math.max(4, (t.watched / max) * 100);
          const finishedPct =
            t.watched > 0 ? columnPct * (t.finished / t.watched) : 0;
          return (
            // The COLUMN is the hover target, not the bar it contains: `justify-end` drops the bar to
            // the bottom of a full-height box, so a bar for two watches is still readable from the
            // 77px of empty space above its 3px bar.
            <div
              key={t.start}
              data-testid="trend-bar"
              onMouseEnter={() => setHovered(t.start)}
              className={cn(
                "flex flex-1 cursor-default flex-col justify-end rounded-t transition-colors",
                hovered === t.start ? "bg-muted" : "hover:bg-muted/60",
              )}
            >
              {/* Two segments of ONE hue rather than two colours: finished and still-going are an
                ordered pair, not two categories, so intensity carries the order. The finished part
                sits on the baseline where it can be compared across weeks by eye. `finished` is
                bucketed by the same key as `watched` (see report_service), so it can never
                exceed the bar it is drawn inside. */}
              <div
                className={cn(
                  "rounded-t transition-colors",
                  hovered === t.start ? "bg-chart/45" : "bg-chart/30",
                )}
                style={{ height: `${columnPct - finishedPct}%` }}
              />
              <div
                className={cn(
                  "transition-colors",
                  finishedPct >= columnPct && "rounded-t",
                  hovered === t.start ? "bg-chart" : "bg-chart/80",
                )}
                style={{ height: `${finishedPct}%` }}
              />
            </div>
          );
        })}
      </div>

      {/* The axis: the bars are consecutive, quiet ones included, so its two ends date them all. */}
      <div
        aria-hidden="true"
        className="flex justify-between text-xs text-muted-foreground/80"
      >
        <span>{bucketLabel(first.start, unit)}</span>
        <span>{bucketLabel(last.start, unit)}</span>
      </div>
    </div>
  );
}

/**
 * One line in a breakdown: the name and its counts, and under them a bar scaled to the BIGGEST
 * value in its own list.
 *
 * Not a percentage of anything: a share of a 0–100% hit rate would make real values (0–3%) a
 * one-pixel sliver on every row. Scaling to the list's own maximum is what makes "one person watched four times what another did" visible at a glance. The bar is
 * the chart hue: amber marks the one action on a screen, not a data series.
 */
function CountLine({
  name,
  note,
  watched,
  finished,
  max,
}: {
  name: ReactNode;
  /** Muted text after the name, e.g. " (disabled)". */
  note?: string;
  watched: number;
  finished: number;
  max: number;
}) {
  return (
    <div className={panelRowClass}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm">
        <span className="min-w-0 break-words font-medium">
          {name}
          {note && <span className="font-normal text-muted-foreground">{note}</span>}
        </span>
        {/* Counts of one thing only: "finished" qualifies "watched", since a series counts as watched on its
            first episode. */}
        <span className="text-[13px] tabular-nums text-muted-foreground">
          <span className="font-medium text-foreground">{watched.toLocaleString()}</span> watched
          {watched > 0 && (
            <>
              , <span className="font-medium text-foreground">{finished.toLocaleString()}</span> finished
            </>
          )}
        </span>
      </div>
      {/* The solid part is what got finished, the faded part what is still going: one hue at two
          intensities because the two are ordered, and the finished part is anchored left so it can
          be compared down the list by eye. */}
      <div
        data-testid="split-bar"
        className="mt-2 flex h-1 overflow-hidden rounded-full bg-secondary"
        aria-hidden="true"
      >
        <div className="h-full bg-chart" style={{ width: `${max > 0 ? (finished / max) * 100 : 0}%` }} />
        <div
          className="h-full bg-chart/30"
          style={{ width: `${max > 0 ? (Math.max(0, watched - finished) / max) * 100 : 0}%` }}
        />
      </div>
    </div>
  );
}

/**
 * A collapsed-by-default section: a one-line toggle, expanding to `children`.
 *
 * `ZeroDisclosure` and `DeletedRows` were the same widget wearing different copy — a button that
 * flips a chevron and reveals a list underneath. This is that widget; each caller supplies only what
 * makes it theirs (the label, and — for `DeletedRows` — the delete-history UI alongside its list).
 */
function Disclosure({
  label,
  openLabel,
  children,
}: {
  /** Button text while collapsed. */
  label: string;
  /** Button text while open, if different (defaults to `label`). */
  openLabel?: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  // Sits inside a flush panel's list: the toggle is a full-width line, and what it opens is more lines.
  return (
    <div className="border-t">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        // The ring is inset: the panel clips its corners, and a ring drawn outside a full-width line is cut off.
        className="inline-flex w-full items-center gap-1 rounded-sm px-4 py-2.5 text-[13px] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-5"
      >
        <Chevron className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        {open ? (openLabel ?? label) : label}
      </button>
      {open && <div className="divide-y border-t">{children}</div>}
    </div>
  );
}

/** Rows with nothing in the window, folded away behind a count.
 *
 *  Seven of ten people reading "0" is a wall of empty bars that says nothing. It is still true, and
 *  still one click away — it just isn't the first thing the page shows you. */
function ZeroDisclosure({
  count,
  noun,
  nounPlural,
  children,
}: {
  count: number;
  noun: string;
  nounPlural: string;
  children: React.ReactNode;
}) {
  if (count === 0) return null;
  return (
    <Disclosure
      label={`${plural(count, noun, nounPlural)} with none in this window`}
    >
      {children}
    </Disclosure>
  );
}

/** The key to every two-tone bar: one hue, solid for finished, faded for still going. Same classes
 *  as the bars, so the swatches cannot drift from what they explain. */
function SplitLegend({ className }: { className?: string }) {
  return (
    <p
      aria-hidden="true"
      data-testid="split-legend"
      className={cn("flex flex-wrap justify-end gap-x-3 text-xs text-muted-foreground", className)}
    >
      <span className="inline-flex items-center gap-1">
        <span className="h-2 w-2 rounded-sm bg-chart" /> Finished
      </span>
      <span className="inline-flex items-center gap-1">
        <span className="h-2 w-2 rounded-sm bg-chart/30" /> Still going
      </span>
    </p>
  );
}

const PEOPLE_SHOWN = 5;

function ByPerson({ people }: { people: EffectivenessReport["per_user"] }) {
  // Someone disabled since keeps their history while they watched, but an idle one is left out: the
  // "none in this window" list is about the people Shortlist serves now.
  const active = people.filter((p) => p.watched > 0);
  const idle = people.filter((p) => p.watched === 0 && p.enabled !== false);
  const max = Math.max(1, ...active.map((p) => p.watched));
  // The first few are shown outright, so the list ends near the foot of the weekly chart beside it
  // (ten left a chart-sized gap under it on a real server). The rest sit behind a disclosure, so
  // they are counted rather than vanishing — the same as ZeroDisclosure does for the IDLE half.
  const shown = active.slice(0, PEOPLE_SHOWN);
  const overflow = active.slice(PEOPLE_SHOWN);

  const line = (p: EffectivenessReport["per_user"][number]) => (
    <CountLine
      key={p.slug}
      name={
        // A link, because "who is this person and what else did they get" is the next question this
        // line provokes. `/users/:id` takes the id, which is why the report carries one — `slug`
        // addresses nothing. `?tab=watched` lands on what they WATCHED.
        <Link
          to={`/users/${p.id}?tab=watched`}
          className="rounded-sm underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {personName(p)}
        </Link>
      }
      note={p.enabled === false ? " (disabled)" : undefined}
      watched={p.watched}
      finished={p.finished}
      max={max}
    />
  );

  return (
    <>
      {active.length === 0 && idle.length === 0 ? (
        <p className="px-4 py-4 text-sm text-muted-foreground sm:px-5">
          No picks in this window.
        </p>
      ) : (
        <>
          {shown.length > 0 && <SplitLegend className="px-4 pt-2 sm:px-5" />}
          {shown.length > 0 && <div className="divide-y">{shown.map(line)}</div>}
          {active.length === 0 && (
            <p className="px-4 py-4 text-sm text-muted-foreground sm:px-5">
              No watched picks in this window.
            </p>
          )}
          {/* Positional, not a fresh claim. This is the TAIL of the list above, in the same
              watched-count ranking, and labelling it "N more people watched something" reused the
              section's own verb, so it read as a second, different finding under the first. */}
          {overflow.length > 0 && (
            <Disclosure
              label={`Show ${plural(overflow.length, "more person", "more people")}`}
              openLabel={`Hide ${plural(overflow.length, "more person", "more people")}`}
            >
              {overflow.map(line)}
            </Disclosure>
          )}
          <ZeroDisclosure count={idle.length} noun="person" nounPlural="people">
            {idle.map(line)}
          </ZeroDisclosure>
        </>
      )}
    </>
  );
}

function ByRow({
  rows,
  reportWindow,
}: {
  rows: EffectivenessReport["per_row"];
  reportWindow: ReportWindow;
}) {
  // Deleted rows are kept — those watches really happened and still count in the totals — but they
  // are history, not something you can act on, so they don't get to crowd out the live rows.
  const live = rows.filter((r) => !r.deleted);
  const gone = rows.filter((r) => r.deleted);
  const max = Math.max(1, ...rows.map((r) => r.watched));

  const line = (r: EffectivenessReport["per_row"][number]) => (
    <CountLine
      key={`${r.slug}-${r.section_key}-${r.library}`}
      name={
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
          <span className={cn("min-w-0 break-words", r.deleted && "text-muted-foreground")}>{r.name}</span>
          {/* A row across >1 library is one collection per library. A {library_name} name
              already reads "✨ Movies …"; otherwise tag which library this line is. */}
          {r.library && !r.name.includes(r.library) && (
            <span className="text-[13px] font-normal text-muted-foreground">{r.library}</span>
          )}
        </span>
      }
      watched={r.watched}
      finished={r.finished}
      max={max}
    />
  );

  return (
    <>
      {live.length === 0 && gone.length === 0 ? (
        <p className="px-4 py-4 text-sm text-muted-foreground sm:px-5">
          No row delivered a pick in this window.
        </p>
      ) : (
        <>
          {live.length > 0 && <div className="divide-y">{live.map(line)}</div>}
          {gone.length > 0 && (
            <DeletedRows
              count={new Set(gone.map((row) => row.slug)).size}
              windowLabel={
                reportWindow === "all" ? "" : WINDOW_PHRASE[reportWindow]
              }
            >
              {gone.map(line)}
            </DeletedRows>
          )}
        </>
      )}
    </>
  );
}

const WHO_WATCHING_KEY = "shortlist.dashboard.whoWatching";
type WhoWatchingView = "person" | "row";

function storedWhoWatchingView(): WhoWatchingView {
  try {
    return localStorage.getItem(WHO_WATCHING_KEY) === "row" ? "row" : "person";
  } catch {
    return "person";
  }
}

/**
 * Who is watching: the people, or the rows, in one panel with a switch between them.
 *
 * The hint is load-bearing: only the top few people are shown outright, so without "most watched
 * first" the fold looks arbitrary rather than like the bottom of a ranking.
 */
function WhoIsWatching({ report, reportWindow }: { report: EffectivenessReport; reportWindow: ReportWindow }) {
  const [view, setViewState] = useState<WhoWatchingView>(storedWhoWatchingView);
  const setView = (next: WhoWatchingView) => {
    setViewState(next);
    try {
      localStorage.setItem(WHO_WATCHING_KEY, next);
    } catch {
      // Nothing to remember it in; the choice holds for this visit.
    }
  };
  return (
    <ReportPanel
      testId="who-is-watching"
      title="Who’s watching"
      flush
      actions={
        <Segmented
          value={view}
          onChange={setView}
          ariaLabel="Group by"
          options={[
            { value: "person", label: "By person" },
            { value: "row", label: "By row" },
          ]}
        />
      }
    >
      {view === "person" ? (
        <ByPerson people={report.per_user} />
      ) : (
        <ByRow rows={report.per_row} reportWindow={reportWindow} />
      )}
    </ReportPanel>
  );
}

/** Deleted rows, folded away — with a way to actually be rid of them.
 *
 *  Hiding is the default because their history is real and still counts in every total above.
 *  But "hidden for ever" is not the same as "gone", and a throwaway test row should not haunt the
 *  dashboard permanently, so clearing is offered too — explicitly, with what it costs stated. */
function DeletedRows({
  count,
  windowLabel,
  children,
}: {
  count: number;
  /** The window the lines above cover, or "" when they already cover all time. */
  windowLabel: string;
  children: React.ReactNode;
}) {
  const [confirming, setConfirming] = useState(false);
  // Clearing is never windowed, so the confirm is built from this all-time list rather than from the
  // lines above: it can name rows the report's window leaves out.
  const history = useDeletedRows();
  const clear = useClearDeletedRows();
  const doomed = history.data ?? [];
  const totalPicks = doomed.reduce((n, r) => n + r.picks, 0);

  return (
    <Disclosure
      label={`Show ${plural(count, "deleted row")}`}
      openLabel={`Hide ${plural(count, "deleted row")}`}
    >
      <p className={cn("text-[13px] text-muted-foreground", panelRowClass)}>
        These rows were removed from Shortlist. Their history still counts in
        the totals above.
      </p>
      {children}
      <div className={panelRowClass}>
      {confirming ? (
        <div
          role="alert"
          className="space-y-2 rounded-md border border-destructive/40 bg-destructive/10 p-3 text-xs"
        >
          <p className="text-foreground">
            Permanently delete the history of{" "}
            {doomed.length === 1 ? "this deleted row" : "these deleted rows"}?
          </p>
          {history.isPending && <p className="text-muted-foreground">Checking what would be deleted…</p>}
          {history.isError && (
            <MutationAlert
              error={history.error}
              fallback="Couldn’t list what would be deleted. Try again."
              onRetry={() => void history.refetch()}
            />
          )}
          <ul className="text-foreground">
            {doomed.map((row) => (
              <li key={row.slug}>
                {row.slug}: {plural(row.picks, "history record")}
              </li>
            ))}
          </ul>
          {/* Name the all-time total, and why it exceeds the lines above. Clearing is never
              windowed, so on a 30-day view "20 records" sits next to a visible 5 + 5 + 5 and reads
              as a bug unless the difference is said out loud.

              "Records", not "picks": for a SHARED row the number counts watch credits, because a
              shared row writes no pick rows at all. Calling those picks is the noun drift the owner
              already rejected once elsewhere on this page. */}
          {totalPicks > 0 && (
            <p className="text-foreground">
              {plural(totalPicks, "history record")} in
              total
              {windowLabel && (
                <>, but the lines above show only {windowLabel}</>
              )}
              .
            </p>
          )}
          {/* Say what it costs BEFORE asking. "The totals above" would under-warn: the same picks
              back each person's lifetime stats and their own pick history, so those drop too. */}
          <p className="text-muted-foreground">
            Their history disappears from every total that counts it, here and on
            each person&rsquo;s page. This can&rsquo;t be undone. Rows that still
            exist are not affected.
          </p>
          {clear.isError && (
            <MutationAlert error={clear.error} fallback="Couldn’t delete the history. Try again." />
          )}
          <div className="flex gap-2">
            <Button
              variant="destructive"
              size="sm"
              loading={clear.isPending}
              disabled={doomed.length === 0}
              onClick={() =>
                clear.mutate(undefined, {
                  onSuccess: () => setConfirming(false),
                })
              }
            >
              Delete the history
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                clear.reset();
                setConfirming(false);
              }}
            >
              Keep it
            </Button>
          </div>
        </div>
      ) : (
        <Button
          variant="ghost"
          size="sm"
          className="-ml-2 h-7 px-2 text-xs text-muted-foreground hover:text-destructive-text"
          onClick={() => setConfirming(true)}
        >
          <Trash2 className="h-3 w-3" aria-hidden />
          Delete their history
        </Button>
      )}
      </div>
    </Disclosure>
  );
}

function ReportBody({
  report,
  reportWindow,
  onWindowChange,
  updating,
}: {
  report: EffectivenessReport;
  reportWindow: ReportWindow;
  onWindowChange: (next: ReportWindow) => void;
  updating: boolean;
}) {
  const { overall, coverage, runs, requests } = report;

  // The payload echoes its window: a mismatch means this is another window's report standing in
  // while the selected one loads, so dim the figures rather than pass them off as current.
  const dim = cn(
    "transition-opacity motion-reduce:transition-none",
    report.window !== reportWindow && "opacity-60",
  );

  // `since === null` is the "all time" window, which by definition can't be narrower than the data.
  const coversEverything =
    report.first_pick !== null &&
    report.since !== null &&
    new Date(report.first_pick) >= new Date(report.since);

  // ONE panel: the title, the window control (it changes every figure under it), the watch sync,
  // a hairline, then the figures.
  const impact = (body: ReactNode, headless = false) => (
    <section
      aria-labelledby="impact-title"
      data-testid="verdict"
      className="min-w-0 overflow-hidden rounded-xl border bg-card text-card-foreground shadow-elevated"
    >
      <div
        className={cn(
          "flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 sm:px-5",
          !headless && "border-b",
        )}
      >
        {/* h2, not h1 — PageHeader above already owns the page's h1 ("Dashboard"), and two of them
            leaves a screen reader with no page title at all. */}
        <h2 id="impact-title" className="text-base font-semibold tracking-tight">
          Impact
        </h2>
        {headless ? (
          <div className="min-w-0 flex-1 basis-80 text-sm text-muted-foreground">{body}</div>
        ) : (
          <>
            <Segmented joined value={reportWindow} onChange={onWindowChange} options={WINDOW_OPTIONS} ariaLabel="Report window" />
            {/* Always mounted so the live region is announced when its text appears, and sized by
                min-width so toggling it never shifts the controls. */}
            <span aria-live="polite" className="min-w-[4.5rem] text-xs text-muted-foreground">
              {updating ? "Updating…" : ""}
            </span>
          </>
        )}
        <span className="md:ml-auto">
          <WatchSyncLine sync={report.watch_sync} />
        </span>
      </div>
      {!headless && (
        <>
          {/* On a young install every window already covers all the data, so the numbers are
              identical whichever button you press — a control that visibly does nothing reads as
              broken. Say why. */}
          {coversEverything && (
            <p className="border-b px-4 py-2 text-[13px] text-muted-foreground sm:px-5">
              Shortlist has only been recording since {formatDate(report.first_pick as string)}, so every window
              covers all of it for now.
            </p>
          )}
          <div className={dim}>{body}</div>
        </>
      )}
    </section>
  );

  if (overall.delivered === 0 && overall.watched === 0) {
    return impact(
      <div className="space-y-3 px-4 py-4 text-sm text-muted-foreground sm:px-5">
        <p>
          {runs.total === 0
            ? "Nothing has been delivered yet. Run all rows from Runs."
            : `No picks delivered or watched in ${WINDOW_PHRASE[reportWindow]}. Try a longer window.`}
        </p>
        <Button asChild variant="outline" size="sm">
          <Link to="/runs">Open Runs</Link>
        </Button>
      </div>,
    );
  }

  // The morning after the first run: rows are delivered and nobody has watched anything yet, ever
  // (the figures are windowed, so they can't say). Six half-empty panels would say "nothing" six times;
  // one card says what happens next. `first_pick` is the day counting started.
  const nothingWatchedYet = !report.ever_watched;
  if (nothingWatchedYet) {
    return (
      <div className="space-y-4">
        {impact(
          <p>
            Nothing watched yet
            {report.first_pick ? `, counting started ${formatDate(report.first_pick)}` : ""}.
          </p>,
          true,
        )}
        <WhatHappensNext enabled={coverage.users_enabled} pendingRequests={requests.pending} />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {impact(<Verdict overall={overall} coverage={coverage} reportWindow={reportWindow} />)}

      <div className={cn("space-y-4", dim)}>
        {/* High up, because it is the one thing here waiting on the owner; under Impact, whose window it follows. */}
        {(requests.sent > 0 || requests.pending > 0) && (
          <RequestsSummary requests={requests} reportWindow={reportWindow} />
        )}

        <ReportPanel title={`Watches per ${report.trend_unit}`} hint={windowCaption(report.window)}>
          <Trend trend={report.trend} unit={report.trend_unit} reportWindow={report.window} />
        </ReportPanel>

        {report.top_titles.length > 0 && <MostWatched titles={report.top_titles} reportWindow={report.window} />}

        <div className="grid gap-4 lg:grid-cols-2">
          <WhoIsWatching report={report} reportWindow={reportWindow} />
          {report.recent.length > 0 && <RecentlyWatched recent={report.recent} />}
        </div>
      </div>
    </div>
  );
}

/**
 * What the dashboard has to say before anyone has watched anything: the next run, what fills this
 * page in, and requests waiting on the owner.
 */
function WhatHappensNext({ enabled, pendingRequests }: { enabled: number; pendingRequests: number }) {
  const schedule = useSchedule();
  // Someone enabled gets no row while paused or held back by their Plex profile, which only the users list says.
  const users = useUsers().data;
  const people = users ? users.filter((user) => !user.departed && userState(user) === "on").length : enabled;
  const next = nextRowRun(schedule.data);
  const paused = useSettings().data?.["paused_all"] === true;
  const line = "flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-4 py-3 sm:px-5";
  // Nothing is claimed about the schedule until it has loaded.
  if (!schedule.data && pendingRequests === 0) return null;
  return (
    <ReportPanel title="What happens next" flush>
      <div className="divide-y divide-border">
        {paused && (
          <div className={line}>
            <span>Everyone is paused, so no rows build.</span>
            <Link to="/settings/system" className="text-sm text-foreground underline-offset-4 hover:underline">
              Settings →
            </Link>
          </div>
        )}
        {!paused && schedule.data && !next && (
          <div className={line}>
            <span>No row has a schedule yet, so rows build only when you run them.</span>
            <Link to="/rows" className="text-sm text-foreground underline-offset-4 hover:underline">
              Rows →
            </Link>
          </div>
        )}
        {!paused && next && (
          <div className={line}>
            <span>
              The next run builds rows for {plural(people, "person", "people")}
            </span>
            <span className="text-sm text-muted-foreground">
              {dayTime(next.at)}, {timeUntil(next.at)}
            </span>
          </div>
        )}
        {pendingRequests > 0 && (
          <div className={line}>
            <span>Requests waiting for approval</span>
            <span className="text-sm">
              <span className="mr-3 font-semibold tabular-nums text-warning">{pendingRequests}</span>
              <Link to="/requests" className="text-foreground underline-offset-4 hover:underline">
                Review →
              </Link>
            </span>
          </div>
        )}
      </div>
    </ReportPanel>
  );
}

/** Sent, watched since, and waiting on you, as one sentence with one way in. */
function RequestsSummary({ requests, reportWindow }: { requests: EffectivenessReport["requests"]; reportWindow: ReportWindow }) {
  const waiting = requests.pending > 0;
  return (
    <section
      aria-label="Requests"
      className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 rounded-xl border bg-card px-4 py-3.5 shadow-elevated sm:px-5"
    >
      <h2 className="text-base font-semibold tracking-tight">Requests</h2>
      <p className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm text-muted-foreground">
        {/* Only the figures that are not zero: "0 sent, 0 watched since" is a row of nothing. */}
        <span>
          {requests.sent > 0 && (
            <>
              <span data-testid="requests-sent">{requests.sent.toLocaleString()}</span> sent
              {requests.watched_after_sent > 0 && (
                <>
                  , {requests.watched_after_sent.toLocaleString()} watched since
                  <span className="sr-only"> in {WINDOW_PHRASE[reportWindow]}</span>
                </>
              )}
              {waiting && ", "}
            </>
          )}
          {waiting && (
            <span className="font-semibold text-warning">{requests.pending.toLocaleString()} awaiting approval</span>
          )}
        </span>
        <Link
          to={waiting ? "/requests" : "/requests?tab=sent"}
          className="text-foreground underline-offset-4 hover:underline"
        >
          {waiting ? "Review →" : "Sent titles →"}
        </Link>
      </p>
    </section>
  );
}

/**
 * The titles landing best, as a shelf of posters — the same thing Plex shows, so it reads at a glance.
 *
 * Each title carries its rank, poster, name and the newest few faces of the people who watched it,
 * so it can be recognised. Eight across on a wide screen; on a phone the shelf scrolls sideways
 * rather than stacking eight posters into one very tall column.
 */
function MostWatched({
  titles,
  reportWindow,
}: {
  titles: EffectivenessReport["top_titles"];
  reportWindow: ReportWindow;
}) {
  const [stripRef, stripStyle] = useScrollStrip<HTMLUListElement>();
  return (
    <ReportPanel title="Most watched from your rows" hint={`${windowCaption(reportWindow)}, by number of people`}>
      <ul
        ref={stripRef}
        style={stripStyle}
        aria-label="Most watched from your rows"
        className={`${scrollStrip} -mx-1 flex gap-3 overflow-x-auto px-1 pb-2 sm:mx-0 sm:grid sm:grid-cols-4 sm:overflow-visible sm:px-0 sm:pb-0 lg:grid-cols-8`}
      >
        {titles.map((t, i) => (
          // `relative` so the tile's sr-only text stays inside the scrolling shelf: absolutely
          // positioned with no positioned ancestor, it escapes the clip and widens the page.
          <li key={`${t.tmdb_id}-${t.media_type}`} className="relative grid w-[128px] shrink-0 content-start gap-1.5 sm:w-auto">
            <div className="relative">
              <TitlePoster
                ratingKey={t.rating_key}
                className="aspect-[2/3] h-auto w-full rounded-md sm:h-auto sm:w-full"
              />
              <span className="absolute left-1.5 top-1.5 inline-flex h-5 min-w-5 items-center justify-center rounded bg-background/80 px-1 text-xs font-semibold tabular-nums text-muted-foreground ring-1 ring-border-strong">
                {i + 1}
              </span>
            </div>
            <p className="truncate text-sm font-medium text-foreground" title={t.title}>
              {t.title}
            </p>
            {t.rows.length > 0 && (
              <p className="line-clamp-2 break-words text-xs text-muted-foreground" title={t.rows.join(", ")}>
                From {t.rows.length === 1 ? t.rows[0] : `${t.rows.length} rows`}
              </p>
            )}
            {/* The faces say who; the count is in words for a screen reader and on hover. The
                TMDB/IMDb/Trakt logos are gone from the tile — three coloured marks per poster were
                the loudest thing on the page. */}
            <div className="flex items-center" title={plural(t.watchers, "watcher")}>
              {t.watcher_sample.length > 0 && (
                <span className="flex -space-x-1">
                  {t.watcher_sample.map((w) => (
                    <UserAvatar key={w.id} userId={w.id} name={w.name} size="xs" labelled className="ring-2 ring-card" />
                  ))}
                </span>
              )}
              <span className="sr-only">
                {plural(t.watchers, "watcher")}
              </span>
            </div>
          </li>
        ))}
      </ul>
    </ReportPanel>
  );
}

/** How many watches show before "See all". The server sends at most 20
 *  (`report_service._recent_watches`), so the list is bounded twice over; the fold is about what is
 *  worth reading at a glance, not about volume. */
const RECENT_SHOWN = 5;

/** A series is credited on its first finished episode, so one not seen out is still being watched. A film has
 *  no middle state. */
function stillWatching(watch: EffectivenessReport["recent"][number]): boolean {
  return watch.media_type === "show" && !watch.finished_at;
}

/**
 * The newest watches, newest first: the title, who, and how long ago.
 *
 * The server sends up to 20 and the extras sit behind a disclosure with a count: a silently capped
 * list reads as "this is everything that happened" when it is not.
 */
function RecentlyWatched({ recent }: { recent: EffectivenessReport["recent"] }) {
  const line = (w: EffectivenessReport["recent"][number], i: number): React.ReactNode => {
    const name = personName(w);
    return (
      <li
        // watched_at (when present) is a stable, unique-enough identity for this list;
        // falling back to the index only for the rare entry missing it.
        key={`${w.username}-${w.title}-${w.watched_at ?? i}`}
        className="flex items-center gap-3 py-3"
      >
        <TitlePoster ratingKey={w.rating_key} className="h-[72px] w-12 sm:h-[72px] sm:w-12" />
        <div className="min-w-0 flex-1 text-[13px]">
          <div className="flex items-baseline justify-between gap-3">
            <p className="min-w-0 break-words text-sm font-medium text-foreground">{w.title}</p>
            {/* How long ago; the full date is on hover. */}
            {w.watched_at && (
              <time
                dateTime={w.watched_at}
                title={longDateTime(w.watched_at)}
                className="shrink-0 whitespace-nowrap text-xs tabular-nums text-muted-foreground"
              >
                {timeAgo(w.watched_at)}
              </time>
            )}
          </div>
          <p className="mt-1 flex min-w-0 items-center gap-2">
            <UserAvatar name={name} userId={w.user_id ?? undefined} size="xs" />
            {/* `user_id` is null once they have left the server: the watch stays, as plain text. */}
            {w.user_id !== null ? (
              <Link
                to={`/users/${w.user_id}?tab=watched`}
                className="min-w-0 truncate rounded-sm underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {name}
              </Link>
            ) : (
              <span className="min-w-0 truncate">{name}</span>
            )}
          </p>
          <p className="mt-1 break-words text-muted-foreground">
            From {w.row}
            {stillWatching(w) && <span className="ml-3 text-foreground">Still watching</span>}
          </p>
        </div>
      </li>
    );
  };

  const [all, setAll] = useState(false);
  const shown = all ? recent : recent.slice(0, RECENT_SHOWN);

  return (
    <ReportPanel
      title="Recently watched"
      actions={
        // No page lists every watch, so "See all" opens the rest here rather than linking away.
        recent.length > RECENT_SHOWN ? (
          <button
            type="button"
            onClick={() => setAll((v) => !v)}
            aria-expanded={all}
            className={cn(quietLink, coarseHitArea)}
          >
            {all ? "Show fewer" : `See all ${recent.length} →`}
          </button>
        ) : undefined
      }
      flush
    >
      <ul aria-label="Recently watched from Shortlist" className="divide-y divide-border px-4 sm:px-5">
        {shown.map(line)}
      </ul>
    </ReportPanel>
  );
}

/**
 * The dashboard tracking report — what got watched, by whom, from which row, over a chosen window.
 *
 * Windowed on purpose. A lifetime-cumulative figure measures how long Shortlist has been installed
 * rather than how good the picks are: a pick stops being creditable once the row drops it, but a
 * lifetime denominator would keep every pick ever delivered, forever.
 */
export function ImpactReport() {
  // Named `reportWindow`, not `window`: shadowing the global would leave it one character away
  // from every reference inside this file and its children.
  const [reportWindow, setReportWindow] = useState<ReportWindow>("30");
  const report = useReport(reportWindow);
  usePrefetchReports(ALL_WINDOWS, report.isSuccess && !report.isPlaceholderData);
  return (
    <QueryBoundary
      query={report}
      skeleton={<ReportSkeleton />}
    >
      {(data) => (
        <ReportBody
          report={data}
          reportWindow={reportWindow}
          onWindowChange={setReportWindow}
          updating={report.isFetching}
        />
      )}
    </QueryBoundary>
  );
}
