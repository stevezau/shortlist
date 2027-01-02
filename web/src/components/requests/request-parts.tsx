import {
  ChevronRight,
  ExternalLink,
  Inbox,
  MoreHorizontal,
  RotateCcw,
  Search,
  Send,
  X,
} from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import {
  ImdbGlyph,
  RadarrGlyph,
  SonarrGlyph,
  TmdbGlyph,
  TraktGlyph,
} from "@/components/brand-glyphs";
import { TitlePoster } from "@/components/title-poster";
import { Why } from "@/components/why";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs } from "@/components/ui/tabs";
import { Link } from "react-router";

import { Select } from "@/components/ui/select";
import { clickedControl } from "@/lib/click-target";
import { capitalise, formatDate, joinList, people, plural } from "@/lib/format";
import { type TitleLink, titleLinks } from "@/lib/title-links";
import { languageName } from "@/lib/requests/request-language";
import { shownLine } from "@/lib/requests/shown-line";
import { watchlistLine } from "@/lib/requests/watchlist-line";
import type { PersonOption } from "@/lib/requests/request-filters";
import type { ArrView } from "@/lib/requests/requests";
import { resolveRowName } from "@/lib/runs/run-rows";
import { sourceName } from "@/lib/rows/sources";
import type { RequestCandidate } from "@/lib/types";
import type { DisplayNameLookup } from "@/lib/people/user-names";
import { Input } from "@/components/ui/input";
import { yearBeside } from "@/lib/title-year";
import { cn } from "@/lib/utils";

/** Everything this page sends the owner to Settings for lives in one card — "Find missing
 *  titles", under the Requests section. The hash lands them on it (`use-hash-scroll.ts`). */
export const SETTINGS_LINK = "/settings#requests";

export function RequestsSkeleton() {
  return (
    <div className="space-y-2">
      {Array.from({ length: 5 }, (_, i) => (
        <Skeleton key={i} className="h-16 w-full" />
      ))}
    </div>
  );
}

function mediaWord(mediaType: RequestCandidate["media_type"]): string {
  return mediaType === "movie" ? "Movie" : "Show";
}

/** "wanted for …": the names when a run recorded them, three at most, else the bare count. `wanters` holds bare
 *  Plex usernames, so every name goes through the lookup to read the same as it does on Users. */
function wantedByLabel(item: RequestCandidate, nameOf: DisplayNameLookup): string {
  const names = (item.wanters ?? []).map(nameOf);
  if (names.length === 0) return `wanted for ${people(item.demand)}`;
  if (names.length <= 3) return `wanted for ${joinList(names)}`;
  return `wanted for ${names[0]}, ${names[1]} and ${(names.length - 2).toLocaleString()} more`;
}

/** The title and its year, the first line of every list here. */
function TitleLine({ item }: { item: RequestCandidate }) {
  return (
    <p className="break-words font-semibold leading-tight">
      {item.title}
      {yearBeside(item) ? <span className="font-normal text-muted-foreground"> ({item.year})</span> : null}
    </p>
  );
}

const LINK_GLYPHS: Record<TitleLink["label"], ReactNode> = {
  TMDB: <TmdbGlyph className="h-3.5 w-3.5 rounded-[2px]" />,
  IMDb: <ImdbGlyph className="h-3.5 w-3.5 rounded-[2px]" />,
  Trakt: <TraktGlyph className="h-3.5 w-3.5" />,
};

type QuickLink = {
  label: string;
  icon: ReactNode;
  href: string;
  strong?: boolean;
};

/** Quick look-it-up links: TMDB and Trakt jump straight to the title by its TMDB id; IMDb is a
 *  too when its id is known, and otherwise searches by name. `lead` prepends extra links (e.g. the sent
 *  log's "Open in Sonarr/Radarr") so they sit in the same row. All open in a new tab. */
function ExternalLinks({
  item,
  lead = [],
}: {
  item: RequestCandidate;
  lead?: QuickLink[];
}) {
  const links: QuickLink[] = [
    ...lead,
    ...titleLinks(item).map((link) => ({ label: link.label, icon: LINK_GLYPHS[link.label], href: link.href })),
  ];
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
      {links.map((link) => (
        <a
          key={link.label}
          href={link.href}
          target="_blank"
          rel="noopener noreferrer"
          className={
            link.strong
              ? "inline-flex items-center gap-1 font-medium text-foreground hover:underline focus-visible:underline"
              : "inline-flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline focus-visible:text-foreground"
          }
        >
          {link.icon}
          {link.label}
          <ExternalLink className="h-3 w-3" aria-hidden="true" />
        </a>
      ))}
    </div>
  );
}

/** Sources whose reason already says it in its row's name, so "via" would only repeat it. */
const NAMED_BY_ROW = new Set(["agent", "watchlist", "suggested", "ai"]);

/**
 * The provenance behind a request: one line per (person, row) that wanted it, with the reason —
 * the seed ("because they watched …") or, for a seedless source, how it was suggested. This is the
 * answer to "where did this come from and why", not just a count.
 */
export function WhyBreakdown({
  why,
  nameOf,
}: {
  why: RequestCandidate["why"];
  nameOf: DisplayNameLookup;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!why || why.length === 0) return null;
  // A popular title can have dozens of wanters — showing every reason is a wall. Show a few, then
  // let the owner expand the rest on demand.
  const LIMIT = 3;
  const shown = expanded ? why : why.slice(0, LIMIT);
  const hidden = why.length - shown.length;
  return (
    <ul className="space-y-0.5 border-l-2 border-muted pl-3 text-xs text-muted-foreground">
      {shown.map((w, i) => (
        <li key={`${w.user}-${w.row}-${i}`}>
          {w.user ? (
            <>
              <span className="font-medium text-foreground/80">{nameOf(w.user)}</span>
              {" in "}
            </>
          ) : (
            // An AI agent row's one list for everyone asks for no one person.
            "For everyone, in "
          )}
          <span>{resolveRowName(w.row, { user: nameOf.onRows(w.user), topSeed: w.seed || undefined })}</span>
          {w.seed ? (
            <span>, because they watched {w.seed}</span>
          ) : w.source && !NAMED_BY_ROW.has(w.source) ? (
            <span>, via {sourceName(w.source)}</span>
          ) : null}
          {w.source === "ai" && ", found by AI"}
        </li>
      ))}
      {why.length > LIMIT && (
        <li>
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="underline-offset-4 hover:text-foreground hover:underline"
          >
            {expanded
              ? "Show fewer"
              : `+${plural(hidden, "more reason")}`}
          </button>
        </li>
      )}
    </ul>
  );
}

/** Full synopsis inside the title's disclosure; older candidates may not have one recorded. */
function Synopsis({ text }: { text: string }) {
  if (!text.trim()) return null;
  return (
    <p className="text-sm leading-relaxed text-muted-foreground" title={text}>
      {text}
    </p>
  );
}

/**
 * Requests are off, but titles queued before that are still on file. The inbox stays readable —
 * hiding it would lose them — but nothing here can be acted on, and it has to say so, because the live
 * "Send to Sonarr/Radarr" button would otherwise look exactly as it does when the feature is on.
 */
export function RequestsOffBanner() {
  return (
    <div className="space-y-2 rounded-lg border border-dashed bg-muted/30 p-4">
      <p className="text-sm font-medium">Requests are off</p>
      <p className="text-sm text-muted-foreground">
        These titles were found before you turned requests off. Nothing here
        can be sent or rejected until you turn them back on.
      </p>
      <Button asChild variant="outline" size="sm">
        <Link to={SETTINGS_LINK}>Go to Settings &rarr; Requests</Link>
      </Button>
    </div>
  );
}

/** What Sonarr/Radarr has for a title right now, in words. Absent when neither app tracks it, which for a
 *  waiting title is the normal case, so nothing is drawn rather than "not found". `needsAction` marks the two
 *  where nothing is coming until a person acts. */
const ARR_STATUS_LABELS: Record<string, { label: string; needsAction?: boolean; hint?: string }> = {
  downloaded: { label: "Downloaded" },
  downloading: { label: "Downloading" },
  queued: { label: "Searching" },
  // Overseerr-route only: no Arr ever reports it.
  awaiting_approval: {
    label: "Waiting for approval",
    needsAction: true,
    hint: "Overseerr is holding it for someone to approve. Approve it there and it goes to Radarr or Sonarr. To approve automatically, change the account requests go out as in Settings → Requests → Download options.",
  },
  // Somebody unmonitored it by hand, or "How much of a show to grab" is None on purpose, so the hint says which
  // it might be.
  unmonitored: {
    label: "Not monitored",
    needsAction: true,
    hint: "Sonarr or Radarr has this title but isn't looking for it, so nothing downloads until it's monitored there. If “How much of a show to grab” is set to None, in Settings → Requests → Download options or on the row, this is expected.",
  },
};

/** Nothing while the answer is still coming: "checking" tells the owner nothing they can act on. */
function ArrStatusWords({ view }: { view: ArrView }) {
  if (view.kind === "unreachable") {
    return (
      <span className="min-w-0 text-[13px] text-warning">
        Can&rsquo;t reach {view.app}
        <Why
          text={`Shortlist couldn't reach ${view.app}. Check it is running and that its URL and API key are right in Settings → Connections.`}
        />
      </span>
    );
  }
  if (view.kind !== "status") return null;
  const shown = ARR_STATUS_LABELS[view.status];
  if (!shown) return null;
  return (
    <span className={cn("min-w-0 text-[13px]", shown.needsAction ? "text-warning" : "text-muted-foreground")}>
      <span>{shown.label}</span>
      {shown.hint && <Why text={shown.hint} />}
    </span>
  );
}

/** How every "why it was not sent automatically" note opens (`_split_eligible` in engine/requests/missing.py),
 *  for the ones that need nothing from the owner: most of the queue carries one, or the row already says it.
 *  Anything else is a finding (a send that failed, a show Sonarr cannot be asked for) and goes on the line. */
const ROUTINE_REASONS = [
  "auto-send is off",
  "wanted by fewer than",
  "rated below",
  "rating below",
  "over your per-run limit",
  "this row's own limit",
  "held by your request filter",
  "on an Arr exclusion list",
  "on the blocklist",
];

/** The note in today's words. Older versions stored two of them with a setting's name, and a title keeps its
 *  note until a run looks at it again. */
function plainReason(detail: string) {
  return detail
    .replace(/^demand below auto_min_demand \((.+)\)/, "wanted by fewer than $1 people, your minimum for automatic sending")
    .replace(/^rating below auto_min_rating \((.+)\)/, "rated below $1, your minimum for automatic sending");
}

function DetailsToggle({
  open,
  onToggle,
  title,
  panelId,
}: {
  open: boolean;
  onToggle: () => void;
  title: string;
  panelId: string;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      className="ml-auto text-muted-foreground sm:ml-0"
      aria-label={`Details for ${title}`}
      aria-expanded={open}
      aria-controls={open ? panelId : undefined}
      onClick={onToggle}
    >
      <ChevronRight aria-hidden="true" className={cn("transition-transform motion-reduce:transition-none", open && "rotate-90")} />
    </Button>
  );
}

/**
 * The "⋯" beside a title's Send button: the ways to take a title off the list, each saying what
 * it does in the menu itself. A suggested title can only be rejected: it is listed for as long as
 * people are shown it. A native `<details>` so it works with no script, closed again by a
 * pick, an outside click or Escape.
 */
function RowMoreMenu({
  title,
  inRows,
  canDismiss,
  disabled,
  onReject,
  onDismiss,
}: {
  title: string;
  /** Whether people have it in their Titles to ask for row, which a rejected title leaves. */
  inRows: boolean;
  canDismiss: boolean;
  disabled: boolean;
  onReject: () => void;
  onDismiss: () => void;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (e: Event) => {
      const menu = ref.current;
      if (!menu?.open) return;
      if (e instanceof KeyboardEvent && e.key !== "Escape") return;
      if (e instanceof MouseEvent && menu.contains(e.target as Node)) return;
      menu.open = false;
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, []);
  const pick = (action: () => void) => () => {
    if (ref.current) ref.current.open = false;
    action();
  };
  return (
    <details ref={ref} className="relative">
      <Button
        asChild
        variant="outline"
        size="icon"
        className="cursor-pointer"
      >
        <summary
          aria-label={`More actions for ${title}`}
          className="list-none [&::-webkit-details-marker]:hidden"
        >
          <MoreHorizontal aria-hidden="true" />
        </summary>
      </Button>
      <div className="absolute right-0 top-10 z-20 w-56 rounded-lg sm:w-72 border border-border-strong bg-elevated py-1 text-left shadow-elevated">
        <button
          type="button"
          disabled={disabled}
          onClick={pick(onReject)}
          className="block w-full px-3 py-2 text-left text-sm font-medium text-destructive-text hover:bg-raised disabled:cursor-not-allowed disabled:opacity-50"
        >
          {inRows ? "Reject: take it out of people’s rows and never suggest it again" : "Reject: never suggest it again"}
        </button>
        {canDismiss && (
          <button
            type="button"
            disabled={disabled}
            onClick={pick(onDismiss)}
            className="block w-full px-3 py-2 text-left text-sm font-medium hover:bg-raised disabled:cursor-not-allowed disabled:opacity-50"
          >
            Dismiss: remove it for now, may come back
          </button>
        )}
      </div>
    </details>
  );
}


export function PendingRow({
  item,
  suggested,
  viaSeerr,
  checked,
  onToggle,
  globalTag,
  preferredLanguages,
  languageModeOn,
  disabled,
  arrView,
  nameOf,
  onSend,
  onDelete,
  onReject,
  busy,
  sending,
}: {
  item: RequestCandidate;
  /** On the Suggested tab: nobody asked for it, so it says who sees it instead. */
  suggested: boolean;
  /** True when requests route through Overseerr, which answers for films and shows alike. */
  viaSeerr: boolean;
  checked: boolean;
  onToggle: (id: number) => void;
  globalTag: string;
  preferredLanguages: string[];
  languageModeOn: boolean;
  /** Requests are off — the row is still readable, but it cannot be selected for sending. */
  disabled: boolean;
  arrView: ArrView;
  nameOf: DisplayNameLookup;
  /** Decide this one title without touching the selection — the toolbar stays for batches. */
  onSend: (id: number) => void;
  onDelete: (id: number) => void;
  onReject: (id: number) => void;
  /** A mutation is in flight somewhere on the page; every row's buttons wait it out. */
  busy: boolean;
  /** THIS row's Send is the one in flight — the spinner belongs on the button that was clicked, not
   *  on the toolbar's, which may be scrolled off the top of a long queue. */
  sending: boolean;
}) {
  // Named from the ROUTE, not from the media type: on the Overseerr route "Already in Radarr" would name an
  // app nothing had asked.
  const app = viaSeerr ? "Overseerr" : item.media_type === "movie" ? "Radarr" : "Sonarr";
  const [open, setOpen] = useState(false);
  const panelId = useId();
  // The global tag is applied at send time and never stored on the candidate, so add it here to show every tag
  // this title will get.
  const tags = [...new Set([...(globalTag ? [globalTag] : []), ...item.tags])];
  const reason = plainReason(item.detail);
  const finding = reason && !ROUTINE_REASONS.some((opening) => reason.startsWith(opening));
  const watchlisted = item.watchlist ?? [];
  const onWatchlist = watchlistLine(watchlisted);
  const shownTo = suggested ? shownLine(item.in_rows ?? [], item.emailed ?? []) : "";
  // For a title people are only shown, `wanters` is who that is, which `shownTo` says already.
  const onlyShown = item.status === "suggested" && shownTo !== "";
  // Someone who wanted it without it being on their Watchlist is still worth naming.
  const onlyWatchlists =
    onWatchlist !== "" && (item.wanters ?? []).every((w) => watchlisted.some((entry) => entry.name === nameOf(w)));
  return (
    // A div, not a <label>: a label may not contain the row's buttons. So click-anywhere-to-select is by hand,
    // and it must leave controls and the opened details alone: opening a title to read up on it must never
    // tick it for the next bulk Reject.
    <div
      onClick={(e) => {
        if (clickedControl(e) || (e.target as Element).closest("[data-details]")) return;
        if (!disabled) onToggle(item.id);
      }}
      className={cn(
        "flex cursor-pointer items-start gap-3 px-4 py-3 transition-colors",
        // Selection is what the whole toolbar acts on, so a picked line says so on the line itself.
        checked ? "bg-raised/40" : "hover:bg-muted/50",
      )}
    >
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-label={`Select ${item.title}`}
        onChange={() => onToggle(item.id)}
        className="mt-1.5 h-4 w-4 shrink-0 accent-primary disabled:cursor-not-allowed disabled:opacity-50"
      />
      <TitlePoster posterPath={item.poster_path} className="sm:h-[60px] sm:w-[40px]" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 space-y-0.5">
            <TitleLine item={item} />
            <p className="text-[13px] text-muted-foreground" title={(item.wanters ?? []).map(nameOf).join(", ") || undefined}>
              {mediaWord(item.media_type)}, {item.rating > 0 && `${item.rating.toFixed(1)}, `}
              {/* Only when a language mode is on and this is not a preferred language: it explains a hold. */}
              {languageModeOn && item.language && !preferredLanguages.includes(item.language) ? (
                <>
                  <span data-testid="language-chip">{languageName(item.language)}</span>,{" "}
                </>
              ) : null}
              {[onlyShown || onlyWatchlists ? "" : wantedByLabel(item, nameOf), onWatchlist, shownTo]
                .filter(Boolean)
                .join(", ")}
            </p>
            {arrView.kind === "unreachable" && (
              <p>
                <ArrStatusWords view={arrView} />
              </p>
            )}
            {/* Deliberately does NOT promise the line goes next run: Sonarr v3 reports no TMDB id, so a show
                sitting in Sonarr stays in this list. */}
            {arrView.kind === "status" && (
              <p className="flex flex-wrap items-baseline gap-x-2 text-[13px]">
                <span>Already in {app}.</span>
                <ArrStatusWords view={arrView} />
              </p>
            )}
            {/* A weak claim, on purpose: nothing here proves the Arr refuses a hand-made add, only that an
                excluded title is never auto-sent. */}
            {item.excluded ? (
              <p className="text-[13px] text-warning">
                {app} was told never to fetch this again, usually by deleting it there ({app} calls it{" "}
                {viaSeerr ? "a blocklist" : "an import exclusion"}). Shortlist never sends it for you; clear it in{" "}
                {app} if you want it back.
              </p>
            ) : null}
            {/* The owner's "don't request these automatically" picks held it; sending it from here is the way
                through, so the note says so rather than reading like an error. */}
            {item.held_by ? (
              <p className="text-[13px] text-warning">
                Held by your request filter ({item.held_by}), so it won&rsquo;t be sent automatically. Send it yourself
                if you want it.
              </p>
            ) : null}
            {finding ? <p className="text-[13px] text-warning">{capitalise(reason)}</p> : null}
            {item.waiting_reason ? <p className="text-[13px] text-warning">{item.waiting_reason}</p> : null}
          </div>
          {/* Decide this title on its own; the toolbar above handles batches. */}
          <div role="group" aria-label={`Actions for ${item.title}`} className="flex shrink-0 items-center gap-2">
            {/* Outline, not filled: the page's one amber control is the bulk bar's Send. */}
            <Button
              size="sm"
              variant="outline"
              loading={sending}
              disabled={disabled || busy}
              onClick={() => onSend(item.id)}
              title={`Send to ${app}`}
              aria-label={`Send to ${app}`}
            >
              {!sending && <Send aria-hidden="true" />}
              Send
            </Button>
            <RowMoreMenu
              title={item.title}
              inRows={(item.in_rows ?? []).length > 0}
              canDismiss={item.status !== "suggested"}
              disabled={disabled || busy}
              onReject={() => onReject(item.id)}
              onDismiss={() => onDelete(item.id)}
            />
            <DetailsToggle open={open} onToggle={() => setOpen((was) => !was)} title={item.title} panelId={panelId} />
          </div>
        </div>
        {open && (
          <div
            id={panelId}
            data-details
            className="mt-3 grid cursor-auto gap-5 border-t pt-4 sm:grid-cols-[minmax(0,1fr)_15rem]"
          >
            <div className="space-y-3">
              <p className="text-sm font-semibold text-muted-foreground">The story</p>
              <Synopsis text={item.overview} />
              <ExternalLinks item={item} />
            </div>
            <div className="space-y-3 sm:border-l sm:pl-5">
              <p className="text-sm font-semibold text-muted-foreground">Why it’s here</p>
              <WhyBreakdown why={item.why} nameOf={nameOf} />
              <div className="space-y-1 text-[13px] text-muted-foreground">
                {item.vote_count > 0 && (
                  <p>
                    Rated {item.rating.toFixed(1)} from {item.vote_count.toLocaleString()} votes
                  </p>
                )}
                {tags.length > 0 && <p>Tags: {tags.join(", ")}</p>}
                {(item.wanters ?? []).length > 3 && (
                  <p>
                    {item.status === "suggested" ? "Shown to" : "Wanted by"} {joinList((item.wanters ?? []).map(nameOf))}
                  </p>
                )}
              </div>
              {reason && !finding && (
                <p className="text-xs text-muted-foreground">Last recorded reason: {reason}</p>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** How each app a title can be sent to is named and drawn. */
const SENT_APPS = {
  radarr: { name: "Radarr", Glyph: RadarrGlyph },
  sonarr: { name: "Sonarr", Glyph: SonarrGlyph },
  overseerr: { name: "Overseerr", Glyph: Inbox },
} as const;

/** The send log: a title that was sent — which app it went to, when, the app's answer,
 *  a link straight into that app, and why it was wanted. */
export function SentRow({
  item,
  radarrUrl,
  sonarrUrl,
  overseerrUrl,
  viaSeerr,
  onClear,
  clearing,
  onRequestAgain,
  requestingAgain,
  arrView,
  nameOf,
}: {
  item: RequestCandidate;
  radarrUrl: string;
  sonarrUrl: string;
  overseerrUrl: string;
  /** Today's route: where "Request again" would send it next. */
  viaSeerr: boolean;
  onClear: (id: number) => void;
  clearing: boolean;
  onRequestAgain: (id: number) => void;
  requestingAgain: boolean;
  arrView: ArrView;
  nameOf: DisplayNameLookup;
}) {
  const [confirmingAgain, setConfirmingAgain] = useState(false);
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const isMovie = item.media_type === "movie";
  // The badge and link are a record of where this title went, so they come from the send itself. A title
  // with no recorded send names no app: today's route may not be the one it took.
  const sentTo = item.sent_via ? SENT_APPS[item.sent_via] : null;
  const nextApp = SENT_APPS[viaSeerr ? "overseerr" : isMovie ? "radarr" : "sonarr"].name;
  const base = item.sent_via
    ? { radarr: radarrUrl, sonarr: sonarrUrl, overseerr: overseerrUrl }[item.sent_via].replace(/\/+$/, "")
    : "";
  // Deep-link straight to the title's page. Overseerr needs no slug at all — its own UI addresses
  // both types by TMDB id — which is why a *seerr send records none. Radarr accepts its TMDB id;
  // Sonarr has NO id URL, only /series/<titleSlug>, so it needs the slug captured at send time.
  // Without a slug (a title sent before we recorded it) fall back to the app's home page rather
  // than a dead link.
  const arrPath =
    item.sent_via === "overseerr"
      ? `${isMovie ? "movie" : "tv"}/${item.tmdb_id}`
      : isMovie
        ? `movie/${item.arr_slug ?? item.tmdb_id}`
        : item.arr_slug
          ? `series/${item.arr_slug}`
          : "";
  const arrLink = base ? `${base}/${arrPath}` : "";
  const lead =
    sentTo && arrLink
      ? [
          {
            label: `Open in ${sentTo.name}`,
            icon: <sentTo.Glyph className="h-3.5 w-3.5 rounded-[2px]" />,
            href: arrLink,
            strong: true,
          },
        ]
      : [];
  return (
    <div className="flex items-start gap-3 px-4 py-3">
      <TitlePoster posterPath={item.poster_path} className="sm:h-[60px] sm:w-[40px]" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 space-y-0.5">
            <TitleLine item={item} />
            <p className="text-[13px] text-muted-foreground" title={(item.wanters ?? []).map(nameOf).join(", ") || undefined}>
              {sentTo ? (
                <>
                  <span>Sent to {sentTo.name}</span>
                  {item.updated_at ? ` on ${formatDate(item.updated_at)}` : ""}
                </>
              ) : (
                <span>{item.updated_at ? `Sent ${formatDate(item.updated_at)}` : "Sent"}</span>
              )}
              , {mediaWord(item.media_type).toLowerCase()},{" "}
              {wantedByLabel(item, nameOf)}
            </p>
            <p>
              <ArrStatusWords view={arrView} />
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              disabled={requestingAgain}
              onClick={() => setConfirmingAgain(true)}
            >
              <RotateCcw aria-hidden="true" />
              Request again
            </Button>
            <Button
              variant="ghost"
              size="sm"
              disabled={clearing}
              onClick={() => onClear(item.id)}
              title={`Removes this from the send log. ${item.title} stays in ${sentTo?.name ?? "the app it was sent to"} and won't be re-requested.`}
            >
              <X aria-hidden="true" />
              Clear
            </Button>
            <DetailsToggle open={open} onToggle={() => setOpen((was) => !was)} title={item.title} panelId={panelId} />
          </div>
        </div>
        {open && (
          <div id={panelId} className="mt-3 space-y-3 border-t pt-4">
            {item.detail ? <p className="text-[13px] text-muted-foreground">{capitalise(item.detail)}</p> : null}
            <WhyBreakdown why={item.why} nameOf={nameOf} />
            <ExternalLinks item={item} lead={lead} />
          </div>
        )}
      </div>
      <Dialog open={confirmingAgain} onOpenChange={setConfirmingAgain}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Request {item.title} again?</DialogTitle>
            <DialogDescription>
              {item.title} goes back on the list so you can send it to {nextApp}{" "}
              again. If auto-send is on, the next run may send it.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmingAgain(false)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                setConfirmingAgain(false);
                onRequestAgain(item.id);
              }}
            >
              Put it back
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** A rejected title — no run will ask Radarr or Sonarr for it again (`_handled_requests` feeds every
 *  rejected row into the engine's skip set). "Allow again" un-rejects it, moving it straight back to
 *  the list (metadata intact) so it can be sent. */
export function RejectedRow({
  item,
  onAllowAgain,
  disabled,
  nameOf,
}: {
  item: RequestCandidate;
  onAllowAgain: (id: number) => void;
  disabled: boolean;
  nameOf: DisplayNameLookup;
}) {
  return (
    <div className="flex items-center justify-between gap-3 px-4 py-3">
      <div className="min-w-0 space-y-0.5">
        <TitleLine item={item} />
        <p className="text-[13px] text-muted-foreground">
          {mediaWord(item.media_type)}, {wantedByLabel(item, nameOf)}
        </p>
      </div>
      <Button variant="ghost" size="sm" className="shrink-0" disabled={disabled} onClick={() => onAllowAgain(item.id)}>
        <RotateCcw aria-hidden="true" />
        Allow again
      </Button>
    </div>
  );
}

/** Which slice of the inbox is on screen: the actionable queue, the send log, or rejected titles. */
export type RequestView = "waiting" | "suggested" | "sent" | "rejected" | "who-asked";

/** A missing title is exactly one media type, so the list can be split by the library it'd land in. */
export type MediaFilter = "all" | "movie" | "show";

/**
 * One refinement control in the filter bar. These are deliberately NOT `Segmented`: sort + rating +
 * votes as chip groups put eleven buttons next to the Waiting/Sent tabs, four of them highlighted
 * (their own defaults), so the tab strip — the only control that changes what you're looking at —
 * was indistinguishable from a rating floor. A labelled dropdown is one quiet control per choice,
 * and a default reads as neutral.
 */
export function FilterSelect<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <label className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      {label}
      <Select
        compact
        value={value}
        onChange={(e) => onChange(e.target.value as T)}
        className="font-medium"
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </Select>
    </label>
  );
}

/** Asked for / Suggested / Sent / Rejected. Tabs, not a row of buttons: they are separate lists, and the refinements
 *  under them are what narrow a list. The count is a pill beside the name; the accessible name keeps
 *  it in brackets ("Sent (23)") so it is read as one phrase. */
export function RequestTabs({
  value,
  tabs,
  onChange,
  idBase,
}: {
  value: RequestView;
  tabs: { value: RequestView; label: string; count: number }[];
  onChange: (next: RequestView) => void;
  /** The `Tabs` id; the list below is its `TabPanel`. */
  idBase: string;
}) {
  return (
    <Tabs
      id={idBase}
      ariaLabel="Which requests to show"
      value={value}
      onChange={onChange}
      options={tabs.map((tab) => ({
        value: tab.value,
        label: tab.label,
        ariaLabel: tab.count ? `${tab.label} (${tab.count.toLocaleString()})` : tab.label,
        count: tab.count > 0 ? tab.count.toLocaleString() : undefined,
      }))}
    />
  );
}

/** One active refinement, removable in place. */
export function FilterChip({
  label,
  removeLabel,
  onRemove,
}: {
  label: string;
  removeLabel: string;
  onRemove: () => void;
}) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-border-strong bg-raised py-0.5 pl-2.5 pr-1 text-xs font-medium text-foreground">
      {label}
      <button
        type="button"
        onClick={onRemove}
        aria-label={removeLabel}
        className="grid h-4 w-4 place-items-center rounded-full hover:bg-primary/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <X className="h-3 w-3" aria-hidden="true" />
      </button>
    </span>
  );
}

/** How many matches the list shows at once. Past this you type another letter rather than scroll —
 *  a list long enough to scroll is the wall this control replaced. */
const PEOPLE_RESULTS = 8;

/**
 * "Wanted by": pick one person, or several, to see only what they asked for — the answer to "what do
 * I need to grab to get this new person up and running" (issue #61).
 *
 * Type to find someone; picked people become chips you can take off again. It was a row of chips for
 * everybody, which is fine for four sharers and unusable for forty: a real server showed eight names
 * and "+35 more people", so finding one person meant expanding the wall and reading all forty-three.
 *
 * One control for both sizes rather than two: with the box empty and focused it lists everyone (up to
 * PEOPLE_RESULTS), so a small server sees its whole roster the moment it clicks, and a large one
 * narrows by typing. Nobody picked still means everybody, so the filter starts out of the way.
 */
export function PeopleFilter({
  people,
  selected,
  onToggle,
  query,
  onQuery,
  offerPeople,
}: {
  people: PersonOption[];
  selected: Set<string>;
  onToggle: (name: string) => void;
  /** The typed text, owned by the page: it also narrows the list to titles, or wanters, matching it. */
  query: string;
  onQuery: (text: string) => void;
  /** False when one person wanted everything — picking them would hide nothing, so no list is offered. */
  offerPeople: boolean;
}) {
  const setQuery = onQuery;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const labelId = useId();
  const listId = useId();

  const chosen = people.filter((p) => selected.has(p.name));
  const q = query.trim().toLowerCase();
  // Matches on the username as well as the shown name: someone searching for the Plex login they
  // invited the person under should still find them.
  const matches = people.filter(
    (p) =>
      !q ||
      p.label.toLowerCase().includes(q) ||
      p.name.toLowerCase().includes(q),
  );
  const visible = matches.slice(0, PEOPLE_RESULTS);
  const hidden = matches.length - visible.length;

  const pick = (name: string) => {
    onToggle(name);
    setQuery("");
    setActive(0);
  };

  return (
    // One search for the two things people look for: a title by its name, or the titles someone
    // wanted. Typing narrows the list once you pause; picking a name from the list makes it
    // a chip, which asks the server for every title of theirs.
    <div className="relative order-first w-full min-w-[12rem] sm:mr-auto sm:max-w-sm sm:flex-1">
      <span id={labelId} className="sr-only">
        Search titles, or pick who wanted them
      </span>
      <Search
        className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
        aria-hidden="true"
      />
      <div>
        <Input
          type="search"
          role="combobox"
          aria-expanded={open && offerPeople}
          aria-controls={listId}
          aria-labelledby={labelId}
          aria-autocomplete="list"
          aria-activedescendant={
            open && offerPeople && visible[active] ? `${listId}-${active}` : undefined
          }
          autoComplete="off"
          className="h-9 w-full pl-8 text-sm"
          placeholder="Search titles or people"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setActive(0);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          // A blur that lands on an option must not close the list before the click registers.
          onBlur={(e) => {
            if (!e.currentTarget.parentElement?.contains(e.relatedTarget)) {
              setOpen(false);
            }
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              setOpen(true);
              setActive((i) => {
                const step = e.key === "ArrowDown" ? 1 : -1;
                const next = i + step;
                return next < 0 ? visible.length - 1 : next % visible.length;
              });
            } else if (e.key === "Enter" && open && offerPeople && visible[active]) {
              e.preventDefault();
              pick(visible[active].name);
            } else if (e.key === "Escape") {
              setOpen(false);
              setQuery("");
            } else if (e.key === "Backspace" && !query) {
              // The usual token-field behaviour: backspace on an empty box takes the last one off.
              const last = chosen[chosen.length - 1];
              if (last) onToggle(last.name);
            }
          }}
        />

        {open && offerPeople && (
          <ul
            id={listId}
            role="listbox"
            className="absolute z-20 mt-1 max-h-72 w-64 overflow-y-auto rounded-md border bg-popover p-1 shadow-lg"
          >
            {visible.length === 0 ? (
              <li className="px-2 py-1.5 text-sm text-muted-foreground">
                Nobody here matches &ldquo;{query.trim()}&rdquo;.
              </li>
            ) : (
              visible.map((person, i) => (
                // The option IS the list item. A `<button role="option">` nested inside a plain
                // `<li>` breaks the listbox's ownership of its options, so assistive tech — and
                // `getByRole("option")` — stop seeing them.
                <li
                  key={person.name}
                  id={`${listId}-${i}`}
                  role="option"
                  // Spelled out rather than left to the contents: the name and the count are
                  // adjacent spans, so the computed name came out as "Sarah2" — which is what a
                  // screen reader would have said, too.
                  // No count for somebody with nothing on this tab: "0" would read as "has never
                  // asked for anything", when it only means "nothing of theirs is on this tab".
                  aria-label={
                    person.count
                      ? `${person.label}, ${plural(person.count, "title")}`
                      : person.label
                  }
                  aria-selected={selected.has(person.name)}
                  onMouseEnter={() => setActive(i)}
                  onMouseDown={(e) => e.preventDefault()} // keep focus in the box
                  onClick={() => pick(person.name)}
                  className={cn(
                    "flex cursor-pointer items-center justify-between gap-3 rounded-sm px-2 py-1.5 text-sm",
                    i === active && "bg-accent text-accent-foreground",
                  )}
                >
                  <span className="min-w-0 truncate">
                    {selected.has(person.name) && "✓ "}
                    {person.label}
                  </span>
                  {person.count > 0 && (
                    <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                      {person.count}
                    </span>
                  )}
                </li>
              ))
            )}
            {hidden > 0 && (
              <li className="px-2 py-1.5 text-xs text-muted-foreground">
                {hidden} more. Keep typing to narrow it down.
              </li>
            )}
          </ul>
        )}
      </div>
    </div>
  );
}

/** Filtered down to nothing. A narrowed list must never read as an empty one, so this names the control
 *  that brings the titles back. Only reachable when a rating, vote, language, people or search filter is
 *  set, since the Movies/Shows split only renders when both types are present and so can never empty a
 *  list on its own, which is what makes "Clear filters" a safe thing to name. */
export function NoMatches({ label }: { label: string }) {
  return (
    <p className="rounded-lg border border-dashed p-3 text-sm text-muted-foreground">
      No {label} title clears these filters. Use{" "}
      <strong className="font-medium text-foreground">Clear filters</strong>{" "}
      above to see them.
    </p>
  );
}
