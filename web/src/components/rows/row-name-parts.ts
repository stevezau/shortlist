import { libraryWords } from "@/components/rows/row-facts";
import { themedName } from "@/lib/rows/collections";
import { SEASON, SEASON_EMOJI } from "@/lib/placeholders";
import { rowDisplayName } from "@/lib/runs/run-rows";
import type { Collection, PlexLibrary } from "@/lib/types";

export type NamedRow = Pick<
  Collection,
  "name" | "theme_name" | "theme_emoji" | "library_keys" | "media" | "season_status"
> &
  Partial<Pick<Collection, "theme_mode" | "agent_scope" | "trailer_row">>;

/** What `RowName` needs to say a row's name. `libraryName` is undefined while the libraries are unknown. */
export function rowNameParts(row: NamedRow, libraries: PlexLibrary[] | undefined) {
  return {
    template: themedName(row, row.name),
    libraryName: libraryWords(row, libraries),
    season: row.season_status?.showing ?? row.season_status?.next ?? undefined,
  };
}

/** The same name as one string, for an accessible label. */
export function readableRowName(row: NamedRow, libraries: PlexLibrary[]): string {
  const { template, libraryName, season } = rowNameParts(row, libraries);
  const withSeason = season
    ? template.replaceAll(SEASON_EMOJI, season.emoji).replaceAll(SEASON, season.name)
    : template;
  const filled = libraryName === undefined ? withSeason : withSeason.replaceAll("{library_name}", libraryName);
  return rowDisplayName(filled) || filled;
}
