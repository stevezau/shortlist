import { changesSummary, type DraftChange } from "@/components/rows/editor/row-draft-diff";
import { Button } from "@/components/ui/button";
import { plural } from "@/lib/format";

/**
 * The one place the editor's draft is saved, pinned to the bottom of the viewport. The editor shows it
 * for a new row, and for a saved one only while there is something to save.
 *
 * On a long page the save button would otherwise be off-screen, and "where did Save go" was the
 * friction a dialog never had. It names what is about to change, because "Save changes" on a page
 * with forty settings is otherwise a leap of faith.
 */
export function RowSaveBar({
  changes,
  isNew,
  saving,
  saveDisabled,
  busyMessage,
  toFillIn,
  onSave,
  onDiscard,
  onCancel,
}: {
  changes: DraftChange[];
  isNew: boolean;
  saving: boolean;
  saveDisabled: boolean;
  /** A nested save must finish before the row can be saved or its draft discarded. */
  busyMessage?: string;
  /** What a new row still needs before it can be added. */
  toFillIn?: string;
  onSave: () => void;
  /** Put the form back to the saved row. */
  onDiscard: () => void;
  /** Leave without adding a new row. */
  onCancel: () => void;
}) {
  const summary = changesSummary(changes);
  return (
    <div
      role="region"
      aria-label="Unsaved changes"
      className="sticky bottom-0 z-10 -mx-4 flex flex-wrap items-center justify-end gap-x-2 gap-y-2 border-t bg-background px-4 py-3 md:-mx-8 md:px-8"
    >
      <p
        className="w-full min-w-0 truncate text-sm text-muted-foreground sm:mr-auto sm:w-auto sm:flex-1"
        title={summary || undefined}
      >
        {busyMessage ?? toFillIn ?? (isNew && changes.length === 0 ? (
          "Not on Plex until you add the row."
        ) : (
          <>
            <span aria-hidden="true" className="mr-2 inline-block size-1.5 rounded-full bg-warning align-middle" />
            <b className="font-semibold text-foreground">
              {changes.length > 0 ? plural(changes.length, "unsaved change") : "Unsaved changes"}
            </b>
            {summary && `, ${summary}`}
          </>
        ))}
      </p>
      {isNew ? (
        <Button variant="ghost" onClick={onCancel} disabled={Boolean(busyMessage)}>
          Cancel
        </Button>
      ) : (
        <Button variant="ghost" onClick={onDiscard} disabled={Boolean(busyMessage)}>
          Discard
        </Button>
      )}
      <Button onClick={onSave} loading={saving} disabled={saveDisabled || Boolean(busyMessage)}>
        {isNew ? "Add row" : "Save changes"}
      </Button>
    </div>
  );
}
