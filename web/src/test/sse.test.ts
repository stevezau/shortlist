import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useSSE } from "@/lib/sse";
import type { RunUserStageEvent } from "@/lib/types";

type Listener = (event: MessageEvent<string>) => void;

class FakeEventSource {
  static instances: FakeEventSource[] = [];

  readonly url: string;
  readonly listeners = new Map<string, Listener[]>();
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, listener: Listener): void {
    const existing = this.listeners.get(name) ?? [];
    this.listeners.set(name, [...existing, listener]);
  }

  close(): void {
    this.closed = true;
  }

  emit(name: string, data: string): void {
    for (const listener of this.listeners.get(name) ?? []) {
      listener({ data } as MessageEvent<string>);
    }
  }
}

function latestSource(): FakeEventSource {
  const source = FakeEventSource.instances.at(-1);
  if (!source) throw new Error("no EventSource was created");
  return source;
}

describe("useSSE", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("opens exactly one connection to /api/events", () => {
    renderHook(() => useSSE({}));

    expect(FakeEventSource.instances).toHaveLength(1);
    expect(latestSource().url).toBe("/api/events");
  });

  it("dispatches run.user.stage to its handler with parsed JSON", () => {
    const onRunUserStage = vi.fn();
    const onRunFinished = vi.fn();
    renderHook(() => useSSE({ onRunUserStage, onRunFinished }));

    const stage: RunUserStageEvent = {
      seq: 0,
      user: "sarah",
      stage: "curating",
      counts: { candidates: 40 },
    };
    act(() => latestSource().emit("run.user.stage", JSON.stringify(stage)));

    expect(onRunUserStage).toHaveBeenCalledExactlyOnceWith(stage);
    expect(onRunFinished).not.toHaveBeenCalled();
  });

  it("ignores malformed event payloads instead of crashing", () => {
    const onRunUserStage = vi.fn();
    renderHook(() => useSSE({ onRunUserStage }));

    act(() => latestSource().emit("run.user.stage", "not json"));

    expect(onRunUserStage).not.toHaveBeenCalled();
  });

  it("dispatches sync.progress and sync.finished to their handlers", () => {
    const onSyncProgress = vi.fn();
    const onSyncFinished = vi.fn();
    renderHook(() => useSSE({ onSyncProgress, onSyncFinished }));

    const progress = { kind: "watched", done: 2, total: 5 };
    act(() => latestSource().emit("sync.progress", JSON.stringify(progress)));
    expect(onSyncProgress).toHaveBeenCalledExactlyOnceWith(progress);
    expect(onSyncFinished).not.toHaveBeenCalled();

    const finished = { kind: "watched", ok: true, count: 5 };
    act(() => latestSource().emit("sync.finished", JSON.stringify(finished)));
    expect(onSyncFinished).toHaveBeenCalledExactlyOnceWith(finished);
  });

  it("tells subscribers of a reconnect on every hello after the first", () => {
    const onReconnect = vi.fn();
    renderHook(() => useSSE({ onReconnect }));

    act(() => latestSource().emit("hello", "{}"));
    expect(onReconnect).not.toHaveBeenCalled();

    act(() => latestSource().onerror?.());
    act(() => vi.advanceTimersByTime(1000));
    act(() => latestSource().emit("hello", "{}"));
    expect(onReconnect).toHaveBeenCalledOnce();
  });

  it("dispatches run.progress to its handler", () => {
    const onRunProgress = vi.fn();
    renderHook(() => useSSE({ onRunProgress }));

    const progress = { run_id: 3, status: "running" };
    act(() => latestSource().emit("run.progress", JSON.stringify(progress)));

    expect(onRunProgress).toHaveBeenCalledExactlyOnceWith(progress);
  });

  it("uses the latest handlers without reopening the connection", () => {
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = renderHook(
      (handlers: Parameters<typeof useSSE>[0]) => useSSE(handlers),
      {
        initialProps: { onRunFinished: first },
      },
    );

    rerender({ onRunFinished: second });
    act(() =>
      latestSource().emit(
        "run.finished",
        JSON.stringify({ run_id: 1, status: "ok" }),
      ),
    );

    expect(FakeEventSource.instances).toHaveLength(1);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledExactlyOnceWith({ run_id: 1, status: "ok" });
  });

  it("reconnects after an error with exponential backoff", () => {
    renderHook(() => useSSE({}));
    const original = latestSource();

    act(() => original.onerror?.());
    expect(original.closed).toBe(true);
    expect(FakeEventSource.instances).toHaveLength(1);

    act(() => vi.advanceTimersByTime(1000));
    expect(FakeEventSource.instances).toHaveLength(2);

    // Second failure: the retry delay doubles to 2s.
    act(() => latestSource().onerror?.());
    act(() => vi.advanceTimersByTime(1999));
    expect(FakeEventSource.instances).toHaveLength(2);
    act(() => vi.advanceTimersByTime(1));
    expect(FakeEventSource.instances).toHaveLength(3);
  });

  it("closes the stream and cancels pending reconnects on unmount", () => {
    const { unmount } = renderHook(() => useSSE({}));
    const source = latestSource();

    act(() => source.onerror?.());
    unmount();

    act(() => vi.advanceTimersByTime(60_000));
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(source.closed).toBe(true);
  });

  it("shares one connection between subscribers, each getting every event", () => {
    const first = vi.fn();
    const second = vi.fn();
    renderHook(() => useSSE({ onRunFinished: first }));
    renderHook(() => useSSE({ onRunFinished: second }));

    expect(FakeEventSource.instances).toHaveLength(1);
    act(() => latestSource().emit("run.finished", JSON.stringify({ run_id: 1, status: "ok" })));
    expect(first).toHaveBeenCalledOnce();
    expect(second).toHaveBeenCalledOnce();
  });

  it("keeps the connection until the last subscriber leaves", () => {
    const stays = vi.fn();
    const leaving = renderHook(() => useSSE({}));
    const remaining = renderHook(() => useSSE({ onRunFinished: stays }));

    leaving.unmount();
    expect(latestSource().closed).toBe(false);
    act(() => latestSource().emit("run.finished", JSON.stringify({ run_id: 1, status: "ok" })));
    expect(stays).toHaveBeenCalledOnce();

    remaining.unmount();
    expect(latestSource().closed).toBe(true);
  });

  it("still tells the others when one subscriber's handler throws", () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const second = vi.fn();
    renderHook(() =>
      useSSE({
        onRunFinished: () => {
          throw new Error("broken subscriber");
        },
      }),
    );
    renderHook(() => useSSE({ onRunFinished: second }));

    act(() => latestSource().emit("run.finished", JSON.stringify({ run_id: 1, status: "ok" })));

    expect(second).toHaveBeenCalledOnce();
    expect(logged).toHaveBeenCalledOnce();
    logged.mockRestore();
  });
});
