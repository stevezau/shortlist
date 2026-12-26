import { useEffect, useRef, useState, type MouseEvent } from "react";

import { scrollBehavior } from "@/lib/scroll-behavior";
import { selectedClass } from "@/lib/selected";
import { atPageBottom } from "@/lib/hooks/use-scroll-spy";
import { scrollStrip, useScrollStrip } from "@/lib/hooks/use-scroll-strip";
import { cn } from "@/lib/utils";

export type RowSection = {
  id: string;
  label: string;
};

/**
 * The row editor's one way around the page: a sticky strip of links to sections that are all on the
 * page at once.
 *
 * The sections are never folded: folding would hide each group's warnings until someone opened it,
 * and a click would then have to scroll, unfold or both.
 *
 * The highlight follows the section in view, read by an IntersectionObserver over a band near the
 * top of the viewport. Between two sections (nothing in the band) the last one stays current rather
 * than flickering back to the first.
 */
export function RowSectionNavigation({ sections }: { sections: RowSection[] }) {
  const [active, setActive] = useState(sections[0]?.id ?? "");
  const [stripRef, stripStyle] = useScrollStrip<HTMLElement>();
  const inBand = useRef(new Set<string>());
  const key = sections.map((section) => section.id).join(",");

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const order = key.split(",");
    const targets = order
      .map((id) => document.getElementById(id))
      .filter((el): el is HTMLElement => el !== null);
    // The band starts below the sticky page chrome and ends 40% of the way down, so the section
    // being read is the one at the top of the screen, not one merely peeking in at the bottom.
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) inBand.current.add(entry.target.id);
          else inBand.current.delete(entry.target.id);
        }
        // At the bottom the last section is current, though the one above it still fills the band.
        const current = atPageBottom() ? order.at(-1) : order.find((id) => inBand.current.has(id));
        if (current) setActive(current);
      },
      { rootMargin: "-96px 0px -60% 0px" },
    );
    targets.forEach((target) => observer.observe(target));
    // The last section is short, so at the very bottom of the page its top may never reach the band.
    const atBottom = () => {
      const last = order.at(-1);
      if (last && atPageBottom()) setActive(last);
    };
    window.addEventListener("scroll", atBottom, { passive: true });
    const band = inBand.current;
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", atBottom);
      band.clear();
    };
  }, [key]);

  const jump = (event: MouseEvent<HTMLAnchorElement>, id: string) => {
    const section = document.getElementById(id);
    if (!section) return;
    event.preventDefault();
    section.scrollIntoView?.({ behavior: scrollBehavior(), block: "start" });
    // Focus follows the jump so the next Tab continues inside the section, not back at the list.
    section.querySelector<HTMLElement>("h2")?.focus({ preventScroll: true });
    // Keep the router's own history state: only the hash changes, so the URL stays linkable.
    window.history.replaceState(window.history.state, "", `#${id}`);
    setActive(id);
  };

  return (
    <nav
      ref={stripRef}
      style={stripStyle}
      aria-label="Row settings sections"
      className={cn(
        scrollStrip,
        // Below the phone's header, and at the very top from `md`, where there is none.
        "sticky top-14 z-20 -mx-4 flex gap-1 overflow-x-auto border-b bg-background px-4 py-2",
        "md:top-0 md:-mx-8 md:px-8",
      )}
    >
      {sections.map((section) => {
        const current = active === section.id;
        return (
          <a
            key={section.id}
            href={`#${section.id}`}
            aria-current={current ? "location" : undefined}
            onClick={(event) => jump(event, section.id)}
            className={cn(
              "flex shrink-0 items-center whitespace-nowrap rounded-md border px-3 py-1.5 text-sm motion-safe:transition-colors",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              current
                ? selectedClass
                : "border-transparent text-muted-foreground hover:bg-elevated hover:text-foreground",
            )}
          >
            {section.label}
          </a>
        );
      })}
    </nav>
  );
}
