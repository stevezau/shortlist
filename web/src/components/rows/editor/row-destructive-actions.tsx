import { useMutation } from "@tanstack/react-query";
import { Eraser, Trash2 } from "lucide-react";
import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { people, plural } from "@/lib/format";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { useDeleteCollection } from "@/lib/queries";
import { themedName } from "@/lib/rows/collections";
import type { Collection } from "@/lib/types";

/**
 * The editor's Danger zone: the two ways to un-ship a row, with their confirmations.
 *
 * They are deliberately not interchangeable and must not look it: "Remove from Plex" takes the
 * collections off the server but keeps the row here, so the next run rebuilds it; "Delete" destroys
 * the row itself. Both reach into someone else's Plex server, so both confirm first, and the
 * removal previews what it WOULD take away (a dry run) before it takes anything. Each sits on its
 * own line with the sentence that says what it does, because a hover title is too easy to miss for
 * a difference this large.
 */
export function RowDestructiveActions({
  collection,
  reach = null,
  onDeleted,
}: {
  collection: Collection;
  /** How many people have the row right now, for the delete line; null when not known. */
  reach?: number | null;
  /** Where to go once the row no longer exists. The editor has to leave. */
  onDeleted?: () => void;
}) {
  const remove = useDeleteCollection();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [cleanupOpen, setCleanupOpen] = useState(false);

  // A dry-run first (what WOULD be removed), then the real removal on confirm.
  const preview = useMutation({
    mutationFn: () => api.cleanupCollection(collection.id, true),
  });
  const cleanup = useMutation({
    mutationFn: () => api.cleanupCollection(collection.id, false),
  });

  return (
    <>
      <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <p className="text-sm font-medium">Take it off Plex for now</p>
          <p className="text-sm text-muted-foreground">
            Deletes its collections from Plex but keeps the row, which the next run
            builds again.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          className="shrink-0 self-start sm:self-auto"
          onClick={() => {
            cleanup.reset();
            preview.reset();
            setCleanupOpen(true);
            preview.mutate();
          }}
          aria-label={`Remove ${themedName(collection, collection.name)} from Plex`}
        >
          <Eraser aria-hidden="true" />
          Remove from Plex…
        </Button>
      </div>
      {/* The default row is deletable too: hiding this on one row would leave it without a control
          every other row has, with nothing on screen saying why. */}
      <div className="flex flex-col gap-3 border-t border-destructive/30 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <p className="text-sm font-medium">Delete this row</p>
          <p className="text-sm text-muted-foreground">
            {reach === null
              ? "Removes this row from Plex for everyone who has it."
              : `Removes this row from Plex for ${people(reach)}.`}
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          loading={remove.isPending}
          onClick={() => setConfirmOpen(true)}
          aria-label={`Delete ${themedName(collection, collection.name)}`}
          className="shrink-0 self-start border-destructive/50 text-destructive-text hover:bg-destructive/10 hover:text-destructive-text sm:self-auto"
        >
          {!remove.isPending && <Trash2 aria-hidden="true" />}
          Delete row…
        </Button>
      </div>

      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete “{themedName(collection, collection.name)}”?</DialogTitle>
            <DialogDescription>
              This removes the row and its Plex collections for everyone who has
              it.{" "}
              {collection.trailer_row ? "Trailer clips no other row uses are deleted within 14 days." : "The titles stay in your library."} This
              can’t be undone.
            </DialogDescription>
          </DialogHeader>
          {/* Inside the dialog, not beside the button that opened it. A failed delete leaves this
              dialog OPEN, and everything behind an open dialog is aria-hidden — so an alert rendered
              out there is invisible to a screen reader and buried under the overlay for everyone
              else. The failure would look like a button that simply did nothing. */}
          {remove.isError && (
            <MutationAlert error={remove.error} fallback="Couldn’t delete this row. Try again." />
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              loading={remove.isPending}
              onClick={() =>
                remove.mutate(collection.id, {
                  onSuccess: () => {
                    setConfirmOpen(false);
                    onDeleted?.();
                  },
                })
              }
            >
              Delete row
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={cleanupOpen}
        onOpenChange={(open) => {
          // A started removal runs on whether or not anyone is watching, and this dialog is the only
          // place its result shows.
          if (!open && cleanup.isPending) return;
          setCleanupOpen(open);
          if (!open) {
            preview.reset();
            cleanup.reset();
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove “{themedName(collection, collection.name)}” from Plex?</DialogTitle>
            <DialogDescription>
              Deletes this row’s collections from Plex for everyone who has it.
              The titles stay in your library and the row’s settings are kept,
              so the next run rebuilds it unless you turn it off or delete it.
            </DialogDescription>
          </DialogHeader>
          {preview.isPending && (
            <p className="text-sm text-muted-foreground">Checking Plex…</p>
          )}
          {preview.isSuccess && !cleanup.isSuccess && (
            <p className="text-sm">
              {preview.data.removed.length === 0
                ? "Nothing to remove. This row has no collections on Plex."
                : `This will remove ${plural(preview.data.removed.length, "collection")} from Plex.`}
            </p>
          )}
          {cleanup.isSuccess && (
            <p role="status" className="text-sm text-success">
              {cleanup.data.message}
            </p>
          )}
          {(preview.isError || cleanup.isError) && (
            <MutationAlert error={preview.error ?? cleanup.error} fallback="Couldn’t reach Plex. Try again." />
          )}
          <DialogFooter>
            <Button variant="outline" disabled={cleanup.isPending} onClick={() => setCleanupOpen(false)}>
              {cleanup.isSuccess ? "Close" : "Cancel"}
            </Button>
            {!cleanup.isSuccess && (
              <Button
                variant="destructive"
                loading={cleanup.isPending}
                disabled={
                  preview.isPending ||
                  // A dry run that FAILED tells us nothing about what is on the server. Leaving the
                  // button live here would fire the real removal with nobody having seen the diff,
                  // which is the one thing plex-safety rule 8 exists to prevent.
                  preview.isError ||
                  (preview.isSuccess && preview.data.removed.length === 0)
                }
                onClick={() => cleanup.mutate()}
              >
                Remove from Plex
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
