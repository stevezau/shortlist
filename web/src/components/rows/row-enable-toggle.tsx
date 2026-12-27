import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ReadableRowName } from "@/components/rows/readable-row-name";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { toInput, themedName } from "@/lib/rows/collections";
import { useLibraries, useSaveCollection } from "@/lib/queries";
import type { Collection } from "@/lib/types";

/** Why a row that is on is still absent from Plex; null when there is nothing to explain. */
function absentLabel(collection: Collection): string | null {
  if (!collection.enabled) return null;
  if ((collection.seasons ?? []).length > 0 && collection.season_status && !collection.season_status.showing) {
    return "On, between seasons";
  }
  if ((collection.show_days ?? []).length > 0 && !collection.shown_today) return "On, hidden today";
  return null;
}

/**
 * A row's on/off switch, with the confirmation turning it off deserves.
 *
 * Shared by the Rows list and the row editor. Removing and deleting stay fenced off at the bottom of
 * the editor, because those reach into other people's Plex and Cancel does not undo them; this is
 * neither, so it belongs with Run now.
 */
export function RowEnableToggle({
  collection,
  showState = false,
  disabled = false,
  onSaving,
  onSaved,
}: {
  collection: Collection;
  /** Say beside the switch that it is saving, or why a row that is on isn't on Plex today. */
  showState?: boolean;
  /** Holds the switch and its Try again, e.g. while a form holding the row saves it. */
  disabled?: boolean;
  /** Called with true when a change starts saving and false once it's done, either way. */
  onSaving?: (saving: boolean) => void;
  /** Called once a change is saved, so a form holding the row can take the new value. */
  onSaved?: (enabled: boolean) => void;
}) {
  const save = useSaveCollection();
  const libraries = useLibraries();
  const [confirmDisable, setConfirmDisable] = useState(false);
  // The save answers only once Plex has been updated, so show what was asked for until it does.
  const enabled = save.isPending && save.variables ? save.variables.body.enabled : collection.enabled;
  // The body is the whole row, so it is built from the row as it is when sent — a retry too. Replaying
  // the request that failed would carry back whatever the row held then, undoing a save made since.
  const setEnabled = (enabled: boolean) => {
    onSaving?.(true);
    save.mutate(
      { id: collection.id, body: { ...toInput(collection), enabled } },
      {
        onSuccess: () => onSaved?.(enabled),
        onSettled: () => onSaving?.(false),
      },
    );
  };

  const state = !showState ? null : save.isPending ? "Saving…" : absentLabel(collection);

  return (
    <>
      <span className="flex items-center gap-2">
        <Switch
          checked={enabled}
          disabled={disabled || save.isPending}
          onCheckedChange={(enabled) =>
            enabled ? setEnabled(true) : setConfirmDisable(true)
          }
          aria-label={`Enable ${themedName(collection, collection.name)}`}
        />
        {state && <span className="text-sm text-muted-foreground">{state}</span>}
      </span>

      {/* The Switch mirrors the SAVED row, so a rejected save just snaps it back — and silently
          reverting is exactly what a click that never landed looks like. */}
      {save.isError && (
        <MutationAlert
          className="order-last w-full"
          error={save.error}
          lead={
            collection.enabled
              ? "This row is still on."
              : "This row is still off."
          }
          fallback="Couldn’t change this row. Try again."
          onRetry={() => {
            const last = save.variables;
            if (last) setEnabled(last.body.enabled);
          }}
          retryDisabled={disabled}
        />
      )}

      {/* A confirmation, because the toggle reaches past this screen: saving it removes the row's
          collections from Plex for everyone who had it, there and then (`rows/changes.py`,
          RECONCILE collection.disable). */}
      <Dialog open={confirmDisable} onOpenChange={setConfirmDisable}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Turn off &ldquo;
              <ReadableRowName row={collection} libraries={libraries.data} className="" />
              &rdquo;?
            </DialogTitle>
            <DialogDescription>
              Switching it off removes the row from Plex now, for everyone who
              has it.{" "}
              {collection.trailer_row
                ? "Settings are kept. Trailer clips no other row uses are deleted within 14 days."
                : "Settings are kept and the titles stay in your library."}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmDisable(false)}>
              Keep it on
            </Button>
            <Button
              onClick={() => {
                setEnabled(false);
                setConfirmDisable(false);
              }}
            >
              Turn it off
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
