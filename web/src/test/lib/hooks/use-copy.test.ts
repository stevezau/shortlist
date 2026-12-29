import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useCopy } from "@/lib/hooks/use-copy";

/** A value that arrives when the test says so, like a report the server is still building. */
function deferred() {
  let resolve!: (value: string) => void;
  const promise = new Promise<string>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

/** Let the settled promise chain run. */
const settle = () => act(async () => void (await vi.advanceTimersByTimeAsync(0)));
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

describe("useCopy", () => {
  const writeText = vi.fn(() => Promise.resolve());

  beforeEach(() => {
    vi.useFakeTimers();
    writeText.mockClear();
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  });
  afterEach(() => vi.useRealTimers());

  it("counts the reset from when a slow copy lands, not from the click", async () => {
    const report = deferred();
    const { result } = renderHook(() => useCopy(2000));

    act(() => result.current.copy(report.promise));
    expect(result.current.state).toBe("copying");
    await wait(5000);
    expect(result.current.state).toBe("copying");

    await act(async () => report.resolve("report"));
    await settle();
    expect(result.current.state).toBe("copied");

    await wait(2000);
    expect(result.current.state).toBe("idle");
  });

  it("ignores an earlier copy that lands after a later one", async () => {
    const slow = deferred();
    const { result } = renderHook(() => useCopy(2000));

    act(() => result.current.copy(slow.promise));
    act(() => result.current.copy("later"));
    await settle();
    await act(async () => slow.resolve("earlier"));
    await settle();

    expect(writeText.mock.calls).toEqual([["later"]]);
    expect(result.current.state).toBe("copied");
  });

  describe("over plain HTTP, where browsers offer no clipboard", () => {
    const copied: string[] = [];
    let allowed = true;

    beforeEach(() => {
      copied.length = 0;
      allowed = true;
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
      Object.defineProperty(document, "execCommand", {
        configurable: true,
        value: () => {
          const box = document.activeElement as HTMLTextAreaElement;
          copied.push(box.value.slice(box.selectionStart, box.selectionEnd));
          return allowed;
        },
      });
    });
    afterEach(() => {
      Reflect.deleteProperty(document, "execCommand");
      document.body.replaceChildren();
    });

    it("copies all of the text, leaves nothing behind and gives the focus back", async () => {
      const button = document.body.appendChild(document.createElement("button"));
      button.focus();
      const { result } = renderHook(() => useCopy());

      act(() => result.current.copy("WXYZ-1234"));
      await settle();

      expect(copied).toEqual(["WXYZ-1234"]);
      expect(result.current.state).toBe("copied");
      expect(document.querySelector("textarea")).toBeNull();
      expect(button).toHaveFocus();
    });

    it("copies from inside an open dialog, which takes the focus back from anything outside it", async () => {
      const dialog = document.body.appendChild(document.createElement("div"));
      dialog.setAttribute("role", "dialog");
      dialog.appendChild(document.createElement("button")).focus();
      let inside = false;
      Object.defineProperty(document, "execCommand", {
        configurable: true,
        value: () => (inside = dialog.contains(document.activeElement)),
      });
      const { result } = renderHook(() => useCopy());

      act(() => result.current.copy("WXYZ-1234"));
      await settle();

      expect(inside).toBe(true);
    });

    it("says so when the browser refuses", async () => {
      allowed = false;
      const { result } = renderHook(() => useCopy());

      act(() => result.current.copy("WXYZ-1234"));
      await settle();

      expect(result.current.state).toBe("error");
      expect(document.querySelector("textarea")).toBeNull();
    });
  });
});
