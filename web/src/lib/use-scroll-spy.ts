import { useEffect, useEffectEvent, useState } from "react";

/** The trace reading line sits below its mobile picker, or below the desktop page gutter. */
export function traceReadingLine(picker: HTMLElement | null): number {
  const height = picker?.getBoundingClientRect().height ?? 0;
  return picker && height > 0
    ? (parseFloat(window.getComputedStyle(picker).top) || 0) + height + 12
    : 24;
}

/** Whether the page can scroll and is at its end, where a short last section never reaches the line. */
export function atPageBottom(): boolean {
  const page = document.documentElement;
  return page.scrollHeight > window.innerHeight && window.scrollY + window.innerHeight >= page.scrollHeight - 2;
}

/**
 * The section being read among `ids`: the last one whose top has reached `readingLine()`, or the last
 * one of all at the bottom of the page. A section inside a hidden tab has no box, so it never counts.
 *
 * Sections are looked up on every pass, so ones that mount later are followed too.
 */
export function useScrollSpy(ids: readonly string[], readingLine: () => number, initial?: string): string {
  const key = ids.join(" ");
  const [active, setActive] = useState(initial ?? ids[0] ?? "");
  const update = useEffectEvent(() => {
    const sections = ids
      .map((id) => document.getElementById(id))
      .filter((el): el is HTMLElement => el !== null && el.closest("[hidden]") === null);
    if (sections.length === 0) return;
    const line = readingLine();
    let current = sections[0]!;
    for (const section of sections) {
      if (section.getBoundingClientRect().top <= line) current = section;
      else break;
    }
    if (atPageBottom()) current = sections.at(-1)!;
    setActive(current.id);
  });

  useEffect(() => {
    let frame = 0;
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    // The body's height covers every section growing, folding or arriving, none of which scrolls.
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(schedule);
    resize?.observe(document.body);
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    schedule();
    return () => {
      cancelAnimationFrame(frame);
      resize?.disconnect();
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
    };
    // A different set of sections (another library's trace) is read again at once.
  }, [key]);

  return active;
}
