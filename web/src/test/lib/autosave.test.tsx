import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import { StrictMode, useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AUTOSAVE_DELAY_MS, useAutosave, useSettingsForm } from "@/lib/autosave";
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

type Form = { tag: string; limit: number };

let form: ReturnType<typeof useSettingsForm<Form>>;

function Section({ server }: { server: Form }) {
  const settingsForm = useSettingsForm(server, (next) => ({
    "requests.tag": next.tag.trim(),
    "requests.max_per_run": next.limit,
  }));
  useEffect(() => {
    form = settingsForm;
  });
  return null;
}

describe("useSettingsForm", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    putSettings.mockReset();
    putSettings.mockImplementation((values) => Promise.resolve(values));
  });
  afterEach(() => vi.useRealTimers());

  const settle = () => act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));

  function renderSection() {
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    const view = (server: Form) => (
      <QueryClientProvider client={client}>
        <Section server={server} />
      </QueryClientProvider>
    );
    const { rerender } = render(view({ tag: "a", limit: 5 }));
    return {
      /** The owner sets both fields on screen. */
      edit: async (tag: string, limit: number) => {
        act(() => form.set({ ...(tag !== form.form.tag && { tag }), ...(limit !== form.form.limit && { limit }) }));
        await settle();
      },
      /** The settings change on the server, as another tab or an assistant changes them. */
      serverChanges: async (server: Form) => {
        rerender(view(server));
        await settle();
      },
    };
  }

  it("sends only the setting that changed, so it cannot undo a change made elsewhere", async () => {
    const { edit } = renderSection();

    await edit("b", 5);
    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "b" });
    await edit("b", 3);
    expect(putSettings).toHaveBeenLastCalledWith({ "requests.max_per_run": 3 });
  });

  it("sends an edit back to the opening value, because the first edit was saved", async () => {
    const { edit } = renderSection();

    await edit("b", 5);
    await edit("a", 5);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "a" });
  });

  it("carries a failed change along with the next one", async () => {
    putSettings.mockRejectedValueOnce(new Error("nope"));
    const { edit } = renderSection();

    await edit("b", 5);
    await edit("b", 3);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "b", "requests.max_per_run": 3 });
  });

  it("resends a key still in flight when it is edited back, so the server ends where the screen is", async () => {
    putSettings.mockReturnValueOnce(new Promise(() => {}));
    const { edit } = renderSection();

    await edit("b", 5);
    await edit("a", 5);

    expect(putSettings).toHaveBeenLastCalledWith({ "requests.tag": "a" });
  });

  it("shows a change made elsewhere to a setting the owner has not edited, and saves nothing", async () => {
    const { serverChanges } = renderSection();

    await serverChanges({ tag: "renamed", limit: 5 });

    expect(form.form.tag).toBe("renamed");
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("never writes back a setting changed elsewhere when the owner edits another", async () => {
    const { edit, serverChanges } = renderSection();

    await serverChanges({ tag: "renamed", limit: 5 });
    await edit("renamed", 3);

    expect(putSettings).toHaveBeenCalledExactlyOnceWith({ "requests.max_per_run": 3 });
  });

  it("keeps an edit that is not saved yet when the server's value changes", async () => {
    putSettings.mockRejectedValueOnce(new Error("nope"));
    const { edit, serverChanges } = renderSection();

    await edit("mine", 5);
    await serverChanges({ tag: "theirs", limit: 9 });

    expect(form.form).toEqual({ tag: "mine", limit: 9 });
  });

  it("follows the server again once an edit has been saved", async () => {
    const { edit, serverChanges } = renderSection();

    await edit("mine", 5);
    await serverChanges({ tag: "mine", limit: 5 });
    await serverChanges({ tag: "theirs", limit: 5 });

    expect(form.form.tag).toBe("theirs");
  });

  it("leaves a space the owner has just typed when the saved value comes back trimmed", async () => {
    const { edit, serverChanges } = renderSection();

    await edit("two ", 5);
    await serverChanges({ tag: "two", limit: 5 });

    expect(form.form.tag).toBe("two ");
  });
});
