import { useEffect, useRef, type RefObject } from "react";

import { eventsUrl } from "./api";
import type {
  RunFinishedEvent,
  RunProgressEvent,
  RunUserStageEvent,
  SyncFinishedEvent,
  SyncProgressEvent,
  UninstallProgressEvent,
} from "./types";

export interface SSEHandlers {
  onRunUserStage?: (event: RunUserStageEvent) => void;
  onRunProgress?: (event: RunProgressEvent) => void;
  onRunFinished?: (event: RunFinishedEvent) => void;
  onUninstallProgress?: (event: UninstallProgressEvent) => void;
  onSyncProgress?: (event: SyncProgressEvent) => void;
  onSyncFinished?: (event: SyncFinishedEvent) => void;
  /** The stream is back after being lost. Events published meanwhile are gone, so refetch or clear
   *  whatever they would have changed. */
  onReconnect?: () => void;
}

const INITIAL_RETRY_MS = 1_000;
const MAX_RETRY_MS = 30_000;

function parseData<T>(raw: string): T | null {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

/** Which handler hears each event the server publishes. */
const HANDLER_BY_EVENT: Record<string, keyof SSEHandlers> = {
  "run.user.stage": "onRunUserStage",
  "run.progress": "onRunProgress",
  "run.finished": "onRunFinished",
  "uninstall.progress": "onUninstallProgress",
  "sync.progress": "onSyncProgress",
  "sync.finished": "onSyncFinished",
};

/** Everyone listening, held as refs so a re-render swaps handlers without touching the connection. */
const subscribers = new Set<RefObject<SSEHandlers>>();

function publish(handler: keyof SSEHandlers, data: unknown): void {
  for (const subscriber of subscribers) {
    try {
      // HANDLER_BY_EVENT pairs each event with its handler; the payload's type follows from that.
      (subscriber.current[handler] as ((event: unknown) => void) | undefined)?.(data);
    } catch (error) {
      // One subscriber's bug must not cost the others this event.
      console.error(error);
    }
  }
}

/** Open the stream, reconnecting with exponential backoff, until the returned function is called. */
function openStream(): () => void {
  let source: EventSource | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let retryMs = INITIAL_RETRY_MS;
  // The server opens every connection with `hello`, so one after the first means a reconnect.
  let greeted = false;

  const connect = (): void => {
    retryTimer = null;
    source = new EventSource(eventsUrl());

    source.onopen = () => {
      retryMs = INITIAL_RETRY_MS;
    };

    source.addEventListener("hello", () => {
      if (greeted) publish("onReconnect", undefined);
      greeted = true;
    });

    for (const [name, handler] of Object.entries(HANDLER_BY_EVENT)) {
      source.addEventListener(name, (event: MessageEvent<string>) => {
        const data = parseData(event.data);
        if (data) publish(handler, data);
      });
    }

    source.onerror = () => {
      source?.close();
      source = null;
      retryTimer = setTimeout(connect, retryMs);
      retryMs = Math.min(retryMs * 2, MAX_RETRY_MS);
    };
  };

  const disconnect = (): void => {
    if (retryTimer !== null) clearTimeout(retryTimer);
    retryTimer = null;
    source?.close();
    source = null;
  };

  // The browser keeps a page someone left, ready for Back, and its stream would stay open with it. A few of
  // those use up every connection it allows, and the next page waits for one.
  const onShow = (event: PageTransitionEvent): void => {
    if (event.persisted && source === null && retryTimer === null) connect();
  };
  window.addEventListener("pagehide", disconnect);
  window.addEventListener("pageshow", onShow);
  connect();

  return () => {
    window.removeEventListener("pagehide", disconnect);
    window.removeEventListener("pageshow", onShow);
    disconnect();
  };
}

let closeStream: (() => void) | null = null;

/**
 * Subscribe to Shortlist's shared event stream (`GET /api/events`).
 *
 * Every caller shares one EventSource, opened by the first and closed with the last: the sidebar
 * listens on every page, and a second connection per tab would use up the few a browser allows one
 * origin over HTTP/1.1. A page still calls this once and fans the events out via the handlers
 * (rules/frontend.md). The server replays nothing, so a late subscriber misses nothing it could
 * have had, and one that was connected before a drop uses `onReconnect` to catch up.
 *
 * Returns nothing on purpose: a `connected` flag would re-render the whole page on every
 * open/error/close for no consumer. A page
 * that needs to know its data may be stale asks about the DATA instead — `runRefetchIntervalMs`
 * (lib/run-format.ts) polls while a run has no `finished_at` — which also covers a stream that is
 * connected but missed a publish, where a socket-level flag reports everything is fine.
 */
export function useSSE(handlers: SSEHandlers): void {
  // Keep the latest handlers in a ref so callers can pass inline objects
  // without re-subscribing every render.
  // Assigned in an effect, not during render: mutating a ref while rendering is unsafe under
  // concurrent rendering, where a render can be discarded or replayed. Safe here because every
  // read is inside an EventSource callback, which can only fire after the commit.
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  });

  useEffect(() => {
    subscribers.add(handlersRef);
    closeStream ??= openStream();
    return () => {
      subscribers.delete(handlersRef);
      if (subscribers.size === 0) {
        closeStream?.();
        closeStream = null;
      }
    };
  }, []);
}
