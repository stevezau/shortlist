import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AUTOSAVE_DELAY_MS, useAutosave, useAutosavedSettings } from "@/lib/autosave";
import type { Settings } from "@/lib/types";

const { putSettings } = vi.hoisted(() => ({
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
}));

vi.mock("@/lib/api", () => ({
  api: { putSettings: (values: Settings) => putSettings(values) },
}));

function Probe({ value, save }: { value: string; save: () => void }) {
  useAutosave(value, save);
  return null;
}

describe("useAutosave", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("writes nothing for merely opening a page, even under StrictMode's double effect", () => {
    // The app mounts under <StrictMode>; in dev it runs every effect twice, which used to defeat a
    // "first render" flag and PUT the whole form back to the server on load.
    const save = vi.fn();
    render(
      <StrictMode>
        <Probe value="a" save={save} />
      </StrictMode>,
    );
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS * 2));
    expect(save).not.toHaveBeenCalled();
  });

  it("saves once after an edit, and again when the edit is reverted", () => {
    const save = vi.fn();
    const { rerender } = render(
      <StrictMode>
        <Probe value="a" save={save} />
      </StrictMode>,
    );
    rerender(
      <StrictMode>
        <Probe value="b" save={save} />
      </StrictMode>,
    );
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS));
    expect(save).toHaveBeenCalledTimes(1);
    rerender(
      <StrictMode>
        <Probe value="a" save={save} />
      </StrictMode>,
    );
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS));
    expect(save).toHaveBeenCalledTimes(2);
  });

  function renderProbe(save: () => void) {
    const view = (value: string) => (
      <StrictMode>
        <Probe value={value} save={save} />
      </StrictMode>
    );
    const { rerender, unmount } = render(view("a"));
    return { edit: (value: string) => rerender(view(value)), unmount };
  }

  it("turns quick edits into one save", () => {
    const save = vi.fn();
    const { edit } = renderProbe(save);

    for (const value of ["b", "bc", "bcd"]) {
      edit(value);
      act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS - 1));
    }
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS));

    expect(save).toHaveBeenCalledTimes(1);
  });

  it("saves a pending edit at once when the page is left, and only once", () => {
    const save = vi.fn();
    const { edit, unmount } = renderProbe(save);

    edit("b");
    unmount();
    expect(save).toHaveBeenCalledTimes(1);
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS));
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("does not save again on leaving once the edit has been saved", () => {
    const save = vi.fn();
    const { edit, unmount } = renderProbe(save);

    edit("b");
    act(() => void vi.advanceTimersByTime(AUTOSAVE_DELAY_MS));
    unmount();

    expect(save).toHaveBeenCalledTimes(1);
  });

  it("writes nothing on leaving a page nothing was edited on", () => {
    const save = vi.fn();
    renderProbe(save).unmount();
    expect(save).not.toHaveBeenCalled();
  });
});

function Section({ tag, limit }: { tag: string; limit: number }) {
  useAutosavedSettings({ tag, limit }, () => ({ "requests.tag": tag, "requests.max_per_run": limit }), {
    changedOnly: true,
  });
  return null;
}

describe("useAutosavedSettings", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    putSettings.mockReset();
    putSettings.mockImplementation((values) => Promise.resolve(values));
  });
  afterEach(() => vi.useRealTimers());

  function renderSection() {
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    const view = (tag: string, limit: number) => (
      <QueryClientProvider client={client}>
        <Section tag={tag} limit={limit} />
      </QueryClientProvider>
    );
    const { rerender } = render(view("a", 5));
    return async (tag: string, limit: number) => {
      rerender(view(tag, limit));
      await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    };
  }

  it("sends only the setting that changed, so it cannot undo a change made elsewhere", async () => {
    const edit = renderSection();

    await edit("b", 5);
    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "b" });
    await edit("b", 3);
    expect(putSettings).toHaveBeenLastCalledWith({ "requests.max_per_run": 3 });
  });

  it("sends an edit back to the opening value, because the first edit was saved", async () => {
    const edit = renderSection();

    await edit("b", 5);
    await edit("a", 5);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "a" });
  });

  it("carries a failed change along with the next one", async () => {
    putSettings.mockRejectedValueOnce(new Error("nope"));
    const edit = renderSection();

    await edit("b", 5);
    await edit("b", 3);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "b", "requests.max_per_run": 3 });
  });

  it("resends a key still in flight when it is edited back, so the server ends where the screen is", async () => {
    putSettings.mockReturnValueOnce(new Promise(() => {}));
    const edit = renderSection();

    await edit("b", 5);
    await edit("a", 5);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "a" });
  });
});
