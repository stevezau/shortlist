import { useState } from "react";

import { QueryBoundary } from "@/components/query-boundary";
import { Badge } from "@/components/ui/badge";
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
import { useCollections } from "@/lib/queries";

/**
 * "Run selected rows" — since rows carry their own schedules, a manual run can target specific rows
 * rather than every one. Only enabled rows are runnable; all start selected. Emits the chosen row ids
 * (the engine's `collection_ids` scope — privacy is unaffected, only the delivery loop narrows).
 */
export function RunRowsDialog({
  onRun,
  isPending,
}: {
  onRun: (collectionIds: number[]) => void;
  isPending: boolean;
}) {
  const [open, setOpen] = useState(false);
  const collections = useCollections();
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
              Rebuild only the chosen rows now.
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
                    className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-2 py-1.5 hover:bg-accent"
                  >
                    <span className="flex min-w-0 items-center gap-2 text-sm">
                      <span className="truncate">{row.name}</span>
                      <Badge
                        variant={row.build === "shared" ? "warning" : "secondary"}
                      >
                        {row.build === "shared" ? "Shared" : "Per person"}
                      </Badge>
                    </span>
                    <Switch
                      checked={!unticked.has(row.id)}
                      onCheckedChange={(on) => toggle(row.id, on)}
                      aria-label={`Include ${row.name}`}
                    />
                  </label>
                ))}
              </div>
            )}
          </QueryBoundary>

          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={selected.length === 0}
              onClick={() => {
                onRun(selected);
                setOpen(false);
              }}
            >
              Run {plural(selected.length, "row")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
