import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "./api";
import { queryKeys } from "./queries";
import { chunk, SEND_BATCH } from "./request-batches";

export type BatchSendProgress = {
  /** Titles whose batch the server has answered, whether or not each was sent. */
  done: number;
  total: number;
  /** Titles the server asked Radarr or Sonarr for, which can be fewer than `done`. */
  sent: number;
  running: boolean;
  stopped: boolean;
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
    let error: unknown = null;
    const snapshot = (running: boolean): BatchSendProgress => ({
      done,
      total: ids.length,
      sent,
      running,
      stopped: stopRequested.current,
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
        show(true);
      }
    } catch (caught) {
      error = caught;
    } finally {
      show(false);
      void queryClient.invalidateQueries({ queryKey: queryKeys.requests });
      void queryClient.invalidateQueries({ queryKey: queryKeys.arrStatus });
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
