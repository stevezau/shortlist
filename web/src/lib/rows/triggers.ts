import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import { TMDB_SHOW_GENRES } from "@/lib/requests/request-holds";
import { TMDB_MOVIE_GENRES } from "@/lib/seasons/season-draft";
import type { CollectionInput, RowRefresh, RowTrigger } from "@/lib/types";
import { dayTime, midSentence, timeOfDay } from "@/lib/when";

export const TRIGGER_EVENTS: readonly { event: RowTrigger["event"]; label: string; media: "movie" | "show" }[] = [
  { event: "finished_film", label: "A film", media: "movie" },
  { event: "finished_episode", label: "An episode", media: "show" },
  { event: "finished_season", label: "A season", media: "show" },
  { event: "finished_show", label: "A whole show", media: "show" },
];

/** The events a row holding this media can refresh on. */
export function eventsFor(media: CollectionInput["media"]) {
  return TRIGGER_EVENTS.filter((one) => media === "both" || one.media === media);
}

/** The row's triggers without those its new media can never fire. */
export function triggersForMedia(triggers: CollectionInput["triggers"], media: CollectionInput["media"]) {
  const offered = new Set(eventsFor(media).map((one) => one.event));
  return (triggers ?? []).filter((trigger) => offered.has(trigger.event));
}

/**
 * The genre names a row's films or shows can carry. TMDB names some differently for each ("Science Fiction" for a
 * film, "Sci-Fi & Fantasy" for a show) and the server matches by name, so a row holding both offers both. `picked`
 * ones are always offered, so they can be unticked.
 */
export function triggerGenres(media: CollectionInput["media"], picked: readonly string[] = []): string[] {
  const listed = [
    ...(media === "show" ? [] : TMDB_MOVIE_GENRES),
    ...(media === "movie" ? [] : TMDB_SHOW_GENRES),
  ].map((genre) => genre.name);
  return [...new Set([...listed, ...picked])].sort((a, b) => a.localeCompare(b));
}

const GAPS: readonly { minutes: number; label: string }[] = [
  { minutes: 10, label: "10 minutes" },
  { minutes: 60, label: "1 hour" },
  { minutes: 360, label: "6 hours" },
  { minutes: 1440, label: "A day" },
];

/** The server refuses a shorter gap on a shared row: a quick change there hints at who watched. */
export const SHARED_MIN_GAP = 60;

/** A gap too short for a shared row raised to the shortest it may have. */
export function sharedGapPatch(
  input: Pick<CollectionInput, "build" | "trigger_gap_minutes">,
): Partial<CollectionInput> {
  const tooShort = input.build === "shared" && input.trigger_gap_minutes != null && input.trigger_gap_minutes < SHARED_MIN_GAP;
  return tooShort ? { trigger_gap_minutes: SHARED_MIN_GAP } : {};
}

/** The gap the server uses when the row names none (`services/watching/refresh.py`). */
export function defaultGap(input: Pick<CollectionInput, "theme_mode" | "build">): number {
  if (input.theme_mode === "agent") return 720;
  return input.build === "shared" ? 60 : 10;
}

/** The "At most once every" choices, with the row's own gap added when it is none of the usual ones. */
export function gapOptions(minutes: number, shared = false): { minutes: number; label: string }[] {
  const offered = shared ? GAPS.filter((gap) => gap.minutes >= SHARED_MIN_GAP) : GAPS;
  if (offered.some((gap) => gap.minutes === minutes)) return [...offered];
  const label = minutes % 60 === 0 ? plural(minutes / 60, "hour") : plural(minutes, "minute");
  return [...offered, { minutes, label }].sort((a, b) => a.minutes - b.minutes);
}

/** The time alone today, else with its day. */
function shortWhen(iso: string, now: Date): string {
  const today = new Date(iso).toDateString() === now.toDateString();
  return today ? timeOfDay(iso) : midSentence(dayTime(iso, now));
}

/** When a waiting refresh will run; null for any other. */
export function dueLine(refresh: RowRefresh, now: Date = new Date()): string | null {
  return refresh.status === "waiting" && refresh.due_at ? `Due ${shortWhen(refresh.due_at, now)}` : null;
}

/** One refresh in words: "14:05, Heat, 3 new titles". Today's needs no date. */
export function refreshLine(refresh: RowRefresh, now: Date = new Date()): string {
  const when = shortWhen(refresh.at, now);
  const outcome =
    refresh.status === "done"
      ? `${plural(refresh.changed, "title")} changed`
      : refresh.status === "unchanged"
        ? "no change"
        : refresh.status === "skipped"
          ? "not refreshed"
          : refresh.status === "running"
            ? "running now"
            : refresh.due_at
              ? "" // `dueLine` says when.
              : "waiting";
  return [when, refresh.title, outcome, refresh.person ? `for ${refresh.person}` : ""].filter(Boolean).join(", ");
}

const POLL_MS = 15_000;

/** A saved row's latest refreshes, asked again while one is waiting or running. */
export function useRowRefreshes(collectionId: number | null) {
  return useQuery({
    queryKey: queryKeys.rowRefreshes(collectionId),
    queryFn: () => api.getRowRefreshes(collectionId ?? 0),
    enabled: collectionId !== null,
    refetchInterval: (query) =>
      query.state.data?.refreshes.some((one) => one.status === "waiting" || one.status === "running")
        ? POLL_MS
        : false,
  });
}
