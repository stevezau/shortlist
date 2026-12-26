import { FlaskConical } from "lucide-react";
import { useState } from "react";

import { QueryBoundary } from "@/components/query-boundary";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { plural } from "@/lib/format";
import { useCollections, useLibraries } from "@/lib/queries";
import { readableRowName } from "@/components/rows/row-name-parts";

/**
 * "Run selected rows" — since rows carry their own schedules, a manual run can target specific rows
 * rather than every one, for real or as a dry run. Only enabled rows are runnable; all start selected.
 * Emits the chosen row ids (the engine's `collection_ids` scope — privacy is unaffected, only the
 * delivery loop narrows).
 */
export function RunRowsDialog({
  onRun,
  isPending,
}: {
  onRun: (collectionIds: number[], dryRun: boolean) => void;
  isPending: boolean;
}) {
  const [open, setOpen] = useState(false);
  const collections = useCollections();
  const libraries = useLibraries();
  const rows = (collections.data ?? []).filter((row) => row.enabled);
  // What the owner has UNticked, so every row starts selected even when the list arrives after the
  // dialog opened, and a background refetch can't wipe a choice.
  const [unticked, setUnticked] = useState<Set<number>>(new Set());
  const selected = rows.filter((row) => !unticked.has(row.id)).map((row) => row.id);

  // Back to "all rows" each time the dialog opens, so it never opens with a stale partial selection.
  const openDialog = () => {
    setUnticked(new Set());
    setOpen(true);
  };

  const run = (dryRun: boolean) => {
    onRun(selected, dryRun);
    setOpen(false);
  };

  const toggle = (id: number, on: boolean) =>
    setUnticked((prev) => {
      const next = new Set(prev);
      if (on) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <>
      {/* The dialog closes as the run is asked for, so this button is where the wait shows. */}
      <Button variant="outline" onClick={openDialog} loading={isPending}>
        Run selected rows…
      </Button>
      <Dialog
        open={open}
        onOpenChange={(next) => (next ? openDialog() : setOpen(false))}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Run selected rows</DialogTitle>
            <DialogDescription>
              Rebuild only the chosen rows now. A dry run shows what would change and writes nothing to Plex.
            </DialogDescription>
          </DialogHeader>

          <QueryBoundary
            query={collections}
            skeleton={
              <div role="status" aria-label="Reading your rows" className="space-y-2">
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-8 w-full" />
              </div>
            }
            isEmpty={() => rows.length === 0}
            empty={
              <p className="py-4 text-sm text-muted-foreground">
                No enabled rows. Enable one on the Rows page.
              </p>
            }
          >
            {() => (
              <div className="max-h-72 space-y-1 overflow-y-auto rounded-lg border bg-elevated p-2">
                {rows.map((row) => (
                  <label
                    key={row.id}
                    className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 hover:bg-raised"
                  >
                    <span className="min-w-0 break-words text-sm">
                      <ReadableRowName row={row} libraries={libraries.data ?? []} />
                      {row.build === "shared" && (
                        <span className="block text-[13px] text-muted-foreground">One row for everyone</span>
                      )}
                    </span>
                    <Switch
                      checked={!unticked.has(row.id)}
                      onCheckedChange={(on) => toggle(row.id, on)}
                      aria-label={`Include ${readableRowName(row, libraries.data ?? [])}`}
                    />
                  </label>
                ))}
              </div>
            )}
          </QueryBoundary>

          <DialogFooter className="gap-2 sm:gap-0">
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button variant="outline" disabled={selected.length === 0} onClick={() => run(true)}>
              <FlaskConical aria-hidden="true" />
              Dry run
            </Button>
            <Button disabled={selected.length === 0} onClick={() => run(false)}>
              Run {plural(selected.length, "row")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
