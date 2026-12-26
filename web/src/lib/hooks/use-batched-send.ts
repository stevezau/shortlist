import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { invalidateAfterSend } from "@/lib/queries";
import { chunk, SEND_BATCH, skippedLines } from "@/lib/requests/request-batches";

export type BatchSendProgress = {
  /** Titles whose batch the server has answered, whether or not each was sent. */
  done: number;
  total: number;
  /** Titles the server asked Radarr or Sonarr for, which can be fewer than `done`. */
  sent: number;
  /** What the server skipped so far, with the reasons (`skippedLines`). */
  skipped: string[];
  running: boolean;
  stopped: boolean;
  /** The server answered with a preview: safe mode is on, so nothing was asked for. */
  dryRun: boolean;
  /** Set when a batch failed; the batches before it went through. */
  error: unknown;
};

/**
 * Sends a long selection in batches of `SEND_BATCH`, one request after another, so the page can show
 * "150 of 1,539 done, 140 sent" and stop between batches. Closing the tab ends the loop and leaves the rest
 * waiting. Leaving the page does the same: the batch in flight finishes, then no more start. Lists refresh once,
 * when the loop ends.
 */
export function useBatchedSend() {
  const queryClient = useQueryClient();
  const [progress, setProgress] = useState<BatchSendProgress | null>(null);
  const stopRequested = useRef(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const start = async (ids: number[]) => {
    stopRequested.current = false;
    let done = 0;
    let sent = 0;
    let dryRun = false;
    // Kept whole, so a reason shared across batches is counted once.
    const outcomes: Parameters<typeof skippedLines>[0] = [];
    let error: unknown = null;
    const snapshot = (running: boolean): BatchSendProgress => ({
      done,
      total: ids.length,
      sent,
      skipped: skippedLines(outcomes),
      running,
      stopped: stopRequested.current,
      dryRun,
      error,
    });
    const show = (running: boolean) => {
      if (mounted.current) setProgress(snapshot(running));
    };
    show(true);
    try {
      for (const batch of chunk(ids, SEND_BATCH)) {
        if (stopRequested.current || !mounted.current) break;
        const result = await api.sendRequests(batch);
        done += batch.length;
        sent += result.sent;
        dryRun ||= result.dry_run;
        outcomes.push(...(result.outcomes ?? []));
        show(true);
      }
    } catch (caught) {
      error = caught;
    } finally {
      show(false);
      invalidateAfterSend(queryClient);
    }
  };

  return {
    progress,
    start,
    /** Lets the batch in flight finish, then sends no more. */
    stop: () => {
      stopRequested.current = true;
    },
    dismiss: () => setProgress(null),
  };
}

export type BatchedSend = ReturnType<typeof useBatchedSend>;
