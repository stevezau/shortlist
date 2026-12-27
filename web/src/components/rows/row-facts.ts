import { joinList } from "@/lib/format";
import { dayTime, midSentence } from "@/lib/when";
import { profileBlocksRows } from "@/lib/people/user-state";
import { targetsLibrary } from "@/lib/rows/placement";
import type { Collection, CollectionInput, PlexLibrary, User } from "@/lib/types";

type Audience = Pick<CollectionInput, "audience" | "audience_user_ids">;

/** The people in a row's audience, on and not paused, whether or not Plex lets their account have a row. */
export function audienceUsers(row: Audience, users: User[]): User[] {
  return users.filter(
    (user) =>
      user.enabled && !user.prefs?.paused && (row.audience === "everyone" || row.audience_user_ids.includes(user.id)),
  );
}

/** The people a row reaches as a run counts them: its audience, minus accounts whose restriction profile blocks rows. */
export function reachedUsers(row: Audience, users: User[]): User[] {
  return audienceUsers(row, users).filter((user) => !profileBlocksRows(user));
}

/** How many people a row reaches; null while the roster is empty or loading, so nothing is claimed on a guess. */
export function rowReach(row: Audience, users: User[]): number | null {
  return users.length === 0 ? null : reachedUsers(row, users).length;
}

/** A saved AI row's theme, as `{theme}` and `{theme_emoji}` take it; undefined when it follows none. */
export function savedTheme(row: Collection | null): { name: string; emoji: string } | undefined {
  return row?.theme_name ? { name: row.theme_name, emoji: row.theme_emoji ?? "" } : undefined;
}

/** The row's media, mid-sentence. */
export function mediaLabel(media: CollectionInput["media"]): string {
  return media === "movie" ? "movies" : media === "show" ? "shows" : "movies and shows";
}

/** The libraries a row lands in: the ones it names, or every library of its type when it names none. */
export function rowLibraries(
  row: Pick<CollectionInput, "library_keys" | "media">,
  libraries: PlexLibrary[],
): PlexLibrary[] {
  return libraries.filter((library) => targetsLibrary(library, row.library_keys, row.media));
}

/** When a row was last built, in the app's one timestamp format, lower-cased to sit mid-sentence:
 *  "Last built today 02:30", then "Last built Fri 9 Oct 02:30". */
export function builtAt(iso: string, now: Date = new Date()): string {
  if (Number.isNaN(new Date(iso).getTime())) return "at an unknown time";
  return midSentence(dayTime(iso, now));
}

/** The row's libraries in words, to fill `{library_name}` where one name stands for all of them; undefined
 *  while the library list is unknown, so the placeholder is left for `RowName` to word. */
export function libraryWords(
  row: Pick<CollectionInput, "library_keys" | "media">,
  libraries: PlexLibrary[] | undefined,
): string | undefined {
  const titles = rowLibraries(row, libraries ?? []).map((library) => library.title);
  return titles.length > 0 ? joinList(titles) : undefined;
}
