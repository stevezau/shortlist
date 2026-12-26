import { useState } from "react";

import { ApiError, apiErrorMessage } from "@/lib/api";
import { useUndoWatchTransfer } from "@/lib/queries";
import type { TransferResult } from "@/lib/types";

/** A 200 is only a restore when it carried no errors AND actually wrote: a refusal comes back as a 200 with
 *  the reason in `errors`, and safe mode forces `dry_run` on even when the real button was pressed. */
function refusal(report: TransferResult): string | null {
  if (report.errors.length > 0) return report.errors[0]!;
  return report.dry_run ? "Safe mode is on, so nothing was written." : null;
}

/** An undo, or its preview, that did not answer with a result. */
export interface UndoFailure {
  id: number;
  reason: string;
  queued: boolean;
}

/** Previewing and restoring a watch snapshot, for every place the page offers it. */
export function useUndoSnapshot() {
  // TWO instances, deliberately. One served both the dry run and the real one, so previewing an
  // undo set `isSuccess`, which disabled the real Undo button and claimed a Plex write that never happened.
  const previewCall = useUndoWatchTransfer();
  const restoreCall = useUndoWatchTransfer();
  // The undo is a mirror too (it removes whatever the snapshot lacks), so it is previewed like a copy.
  const [preview, setPreview] = useState<{ id: number; report: TransferResult } | null>(null);
  // WHICH snapshot the last real undo restored, and for WHICH account: the mutation's own `isSuccess`
  // cannot say, so restoring an older snapshot marked a later copy's Undo as done.
  const [undone, setUndone] = useState<{ id: number; userId: number } | null>(null);
  // Scoped to the snapshot, so a failure does not render under every one of them.
  const [failure, setFailure] = useState<UndoFailure | null>(null);

  const failed = (id: number) => (error: unknown) =>
    setFailure({
      id,
      queued: error instanceof ApiError && error.queued,
      reason: apiErrorMessage(error, "Try again."),
    });

  return {
    preview,
    undone,
    failure,
    previewing: previewCall.isPending,
    restoring: restoreCall.isPending,
    previewSnapshot: (id: number) => {
      setFailure(null);
      previewCall.mutate(
        { snapshot_id: id, dry_run: true },
        { onSuccess: (report) => setPreview({ id, report }), onError: failed(id) },
      );
    },
    restore: (id: number, userId: number) => {
      setFailure(null);
      restoreCall.mutate(
        { snapshot_id: id, dry_run: false },
        {
          onSuccess: (report) => {
            const reason = refusal(report);
            if (reason !== null) {
              setFailure({ id, reason, queued: false });
              return;
            }
            setPreview(null);
            setUndone({ id, userId });
          },
          onError: failed(id),
        },
      );
    },
    /** For a new copy: it changes the account an earlier preview, verdict or failure described. */
    reset: () => {
      setPreview(null);
      setUndone(null);
      setFailure(null);
    },
  };
}
