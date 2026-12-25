import { toInput } from "@/lib/collections";
import { settingString } from "@/lib/format";
import { dayTime } from "@/lib/when";
import { DEFAULT_ROW_SLUG } from "@/lib/constants";
import { AI_KIND_META, KIND_META } from "@/lib/row-kind-meta";
import { targetsLibrary } from "@/lib/placement";
import { maxSeedsSeed } from "@/lib/row-globals";
import { isAiRow, rowKindOf } from "@/lib/row-kinds";
import type { Collection, CollectionInput, PlexLibrary, Settings, User } from "@/lib/types";

type Audience = Pick<CollectionInput, "audience" | "audience_user_ids">;

/** The people a row reaches as the engine counts them: enabled, not paused, and in its audience. */
export function reachedUsers(row: Audience, users: User[]): User[] {
  return users.filter(
    (user) =>
      user.enabled && !user.prefs?.paused && (row.audience === "everyone" || row.audience_user_ids.includes(user.id)),
  );
}

/** How many people a row reaches; null while the roster is empty or loading, so nothing is claimed on a guess. */
export function rowReach(row: Audience, users: User[]): number | null {
  return users.length === 0 ? null : reachedUsers(row, users).length;
}

/** A saved AI row's theme, as `{theme}` and `{theme_emoji}` take it; undefined when it follows none. */
export function savedTheme(row: Collection | null): { name: string; emoji: string } | undefined {
  return row?.theme_name ? { name: row.theme_name, emoji: row.theme_emoji ?? "" } : undefined;
}

/** "1 person", "4 people". */
export function peopleCount(count: number): string {
  return count === 1 ? "1 person" : `${count} people`;
}

/** "Movies & TV Shows", the way the row's media reads in a sentence. */
export function mediaLabel(media: CollectionInput["media"]): string {
  return media === "movie" ? "Movies" : media === "show" ? "TV Shows" : "Movies & TV Shows";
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
  return dayTime(iso, now).replace(/^(Today|Yesterday|Tomorrow)\b/, (word) => word.toLowerCase());
}

/** The row's kind in the words the kind picker uses: "Picked for You", "Seasonal", "AI row"… */
export function rowKindTitle(collection: Collection, settings: Settings | undefined): string {
  const input = toInput(collection);
  if (isAiRow(input)) return AI_KIND_META.title;
  const { kind } = rowKindOf(input, {
    isDefault: collection.slug === DEFAULT_ROW_SLUG,
    globalMaxSeeds: maxSeedsSeed(settings),
    defaultRowName: settingString(settings ?? {}, "row.name_template"),
  });
  return KIND_META[kind].title;
}

/** "1 override", "3 overrides", or null when none of these settings departs from the server default. */
export function overridesHint(input: CollectionInput, keys: readonly (keyof CollectionInput)[]): string | null {
  const count = keys.filter((key) => input[key] !== null && input[key] !== undefined).length;
  if (count === 0) return null;
  return count === 1 ? "1 override" : `${count} overrides`;
}
