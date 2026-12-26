import { RowName } from "@/components/rows/row-name";
import { rowNameParts, type NamedRow } from "@/components/rows/row-name-parts";
import type { PlexLibrary } from "@/lib/types";

/** A row's configured name in words: its libraries and season by name, any other placeholder as plain words. */
export function ReadableRowName({
  row,
  libraries,
  className,
}: {
  row: NamedRow;
  /** Until these have loaded, `{library_name}` reads "each library". */
  libraries?: PlexLibrary[];
  className?: string;
}) {
  const { template, libraryName, season } = rowNameParts(row, libraries);
  return <RowName name={template} libraryName={libraryName} season={season} className={className} plain />;
}
