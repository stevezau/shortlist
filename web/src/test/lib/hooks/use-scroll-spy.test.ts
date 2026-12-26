import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useScrollSpy } from "@/lib/hooks/use-scroll-spy";

/** A section whose top sits at `top` px from the top of the window. */
function section(id: string, top: number, parent: HTMLElement = document.body): void {
  const el = document.createElement("section");
  el.id = id;
  el.getBoundingClientRect = () => ({ top }) as DOMRect;
  parent.append(el);
}

function scrollPage() {
  act(() => {
    window.dispatchEvent(new Event("scroll"));
    vi.advanceTimersToNextFrame();
  });
}

const line = () => 100;

describe("useScrollSpy", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
    delete (document.documentElement as { scrollHeight?: number }).scrollHeight;
  });

  it("starts where it is told, then follows the last section that reached the reading line", () => {
    section("a", -300);
    section("b", 100);
    section("c", 400);
    const { result } = renderHook(() => useScrollSpy(["a", "b", "c"], line, "c"));
    expect(result.current).toBe("c");

    scrollPage();

    expect(result.current).toBe("b");
  });

  it("marks the last section at the bottom of the page, where it never reaches the line", () => {
    section("a", -300);
    section("b", 500);
    Object.defineProperty(document.documentElement, "scrollHeight", { configurable: true, value: 2000 });
    vi.stubGlobal("innerHeight", 800);
    vi.stubGlobal("scrollY", 1200);
    const { result } = renderHook(() => useScrollSpy(["a", "b"], line));

    scrollPage();

    expect(result.current).toBe("b");
  });

  it("ignores sections in a hidden tab, and follows one that arrives later", () => {
    const hidden = document.createElement("div");
    hidden.hidden = true;
    document.body.append(hidden);
    section("a", -300);
    section("tucked", 0, hidden);
    const { result } = renderHook(() => useScrollSpy(["a", "tucked", "late"], line));
    scrollPage();
    expect(result.current).toBe("a");

    section("late", 50);
    scrollPage();

    expect(result.current).toBe("late");
  });
});
