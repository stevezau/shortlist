import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { renderRowName, sampleLibraryName } from "@/lib/format";
import type { CollectionInput } from "@/lib/types";

/**
 * A row's Plex description (issue #120). Optional: empty means Shortlist leaves the description on
 * Plex alone, which is what keeps a value set in another tool.
 */
export function RowDescriptionField({
  value,
  onChange,
}: {
  value: string;
  onChange: (description: string) => void;
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor="row-description">Description</Label>
      <Textarea
        id="row-description"
        value={value}
        maxLength={2000}
        onChange={(e) => onChange(e.target.value)}
        placeholder="e.g. Picked for {user} from what they've watched"
      />
      {/* The placeholders are named in running text rather than with <TemplateVarsHint />: the
          name field already lists them, and a second list reads as a second set. */}
      <p className="text-sm text-muted-foreground">
        Shown when the row is opened, from the next run. Same placeholders as
        the name. Empty leaves Plex&rsquo;s own description alone.
      </p>
    </div>
  );
}

/**
 * A row's Plex sort-title prefix (issue #120). Optional, like the description. It lives with the
 * row's placement rather than its look because that is what it decides: where the row sits.
 */
export function RowSortPrefixField({
  value,
  rowName,
  media,
  season,
  theme,
  onChange,
}: {
  value: string;
  /** The row's name as typed, for the "sorts as" example. */
  rowName: string;
  /** The row's media type, which decides the library the example fills {library_name} with. */
  media: CollectionInput["media"];
  /** What the example fills {season} and {theme} with: the row's own, as on the Plex card. Left out,
   *  the shared samples. */
  season?: { name: string; emoji: string };
  theme?: { name: string; emoji: string };
  onChange: (sortTitlePrefix: string) => void;
}) {
  const hasPrefix = value.trim() !== "";
  const sampleLibrary = sampleLibraryName(media);
  const shownName = renderRowName(rowName, "Fargo", "Sarah", sampleLibrary, season, theme);
  return (
    <div className="space-y-2 border-t pt-4">
      <Label htmlFor="row-sort-title-prefix">Sort title prefix</Label>
      <Input
        id="row-sort-title-prefix"
        value={value}
        maxLength={64}
        onChange={(e) => onChange(e.target.value)}
        placeholder="e.g. !010_"
        className="w-48"
      />
      <p className="text-sm text-muted-foreground">
        Goes in front of the name to set its sort order in the library&rsquo;s
        Collections tab, from the next run. The shelf position above moves
        the row on the Recommended shelf. Empty leaves Plex&rsquo;s sort order
        alone.
      </p>
      {hasPrefix && rowName.trim() !== "" && (
        <p className="text-sm">
          Sorts as{" "}
          <span className="font-mono">
            {value}
            {shownName}
          </span>
          {rowName !== shownName && (
            <span className="text-muted-foreground">
              {" "}
              for Sarah, browsing {sampleLibrary}
            </span>
          )}
        </p>
      )}
    </div>
  );
}
