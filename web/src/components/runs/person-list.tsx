import { AlertCircle, ChevronRight } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { StepMeter } from "@/components/runs/step-meter";
import { formatTimer } from "@/lib/format";
import { useLiveClock } from "@/lib/hooks/use-live-clock";
import { personName } from "@/lib/people/user-names";
import { groupPeople } from "@/lib/runs/run-people";
import { newTitles } from "@/lib/runs/run-rows";
import { personStatus } from "@/lib/runs/run-stages";
import { isHidden } from "@/lib/is-hidden";
import type { RunLogEntry, RunUserResult } from "@/lib/types";
import { cn } from "@/lib/utils";

/** With more people than this, the list gets a search box. */
const SEARCH_OVER = 10;
/** Room for the heading that sticks to the top of the list. */
const HEADING_PX = 32;

function matches(person: RunUserResult, query: string): boolean {
  return person.username.toLowerCase().includes(query) || personName(person).toLowerCase().includes(query);
}

/** Up and Down move through people, Home and End jump to the ends. Each shows as you reach them, unless there is no
 *  room beside the list for them: then showing one would hide the list you are moving through. */
function moveSelection(event: KeyboardEvent<HTMLDivElement>, panelId: string) {
  const tabs = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
  const index = tabs.indexOf(event.target as HTMLButtonElement);
  if (index < 0) return;
  const targets: Record<string, number> = {
    ArrowDown: (index + 1) % tabs.length,
    ArrowUp: (index + tabs.length - 1) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  };
  const next = targets[event.key];
  if (next === undefined) return;
  event.preventDefault();
  tabs[next]?.focus();
  const panel = document.getElementById(panelId);
  if (!panel || !isHidden(panel)) tabs[next]?.click();
}

/** Everyone in a run, once: failures first, then who is being worked on, then the rest by name. */
export function PersonList({
  users,
  live,
  notPrivate,
  selected,
  onSelect,
  panelId,
}: {
  users: RunUserResult[];
  /** Each started person's newest log line while the run is going; undefined once it has finished. */
  live: Map<string, RunLogEntry> | undefined;
  /** Slugs of the people this run found could see rows that are not theirs. */
  notPrivate: ReadonlySet<string>;
  selected: string;
  onSelect: (slug: string) => void;
  /** The panel showing the selected person. Each tab's id is `<panelId>-<slug>`. */
  panelId: string;
}) {
  const [query, setQuery] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const now = useLiveClock(live !== undefined);
  const wanted = query.trim().toLowerCase();
  const groups = groupPeople(wanted ? users.filter((user) => matches(user, wanted)) : users, live);
  const shown = groups.flatMap((group) => group.people);
  // One Tab stop: the selected person, or the first one when a search hides them.
  const tabStop = shown.some((user) => user.slug === selected) ? selected : shown[0]?.slug;
  const headed = groups.length > 1 || live !== undefined || groups[0]?.label === "Failed";

  // Scrolls the list only, never the page: `scrollIntoView` would move both.
  useEffect(() => {
    const box = list.current;
    const tab = box?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!box || !tab) return;
    if (tab.offsetTop - HEADING_PX < box.scrollTop) box.scrollTop = tab.offsetTop - HEADING_PX;
    else if (tab.offsetTop + tab.offsetHeight > box.scrollTop + box.clientHeight)
      box.scrollTop = tab.offsetTop + tab.offsetHeight - box.clientHeight;
  }, [selected]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {users.length > SEARCH_OVER && (
        <div className="p-3">
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Find a person"
            aria-label="Find a person in this run"
            className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
      )}
      <div
        ref={list}
        role="tablist"
        aria-label="People in this run"
        aria-orientation="vertical"
        onKeyDown={(event) => moveSelection(event, panelId)}
        className="relative min-h-0 flex-1 pb-2 lg:overflow-y-auto"
      >
        {/* One flat list, so someone moving to another heading keeps their button, and the focus on it. */}
        {groups.flatMap(({ label, people }) => [
          headed && (
            <p
              key={`heading:${label}`}
              className="sticky top-0 z-10 bg-card px-4 pb-1 pt-3 text-xs font-medium text-faint-foreground tabular-nums"
            >
              {label} <span className="ml-1 font-normal">{people.length}</span>
            </p>
          ),
          ...people.map((person) => {
            const entry = label === "Working now" ? live?.get(person.slug) : undefined;
            const added = newTitles(person.breakdown);
            const since = entry?.ts ? Date.parse(entry.ts) : NaN;
            const timer = Number.isFinite(since) ? formatTimer(now - since) : "";
            const isSelected = person.slug === selected;
            return (
              <button
                key={person.slug}
                type="button"
                role="tab"
                id={`${panelId}-${person.slug}`}
                aria-controls={panelId}
                aria-selected={isSelected}
                tabIndex={person.slug === tabStop ? 0 : -1}
                onClick={() => onSelect(person.slug)}
                className={cn(
                  "flex min-h-11 w-full items-center gap-3 px-4 py-1.5 text-left text-sm transition-colors hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring lg:min-h-9",
                  // On a phone the list and the person take turns, so nobody in the list is on screen.
                  isSelected && "lg:bg-raised lg:shadow-selected-y",
                )}
              >
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-3">
                    <span className="min-w-0 flex-1 break-words">{personName(person)}</span>
                    {entry && <StepMeter stage={entry.stage} />}
                  </span>
                  {entry && (
                    <span className="flex items-baseline gap-3 text-[13px] text-muted-foreground">
                      <span className="min-w-0 flex-1 truncate">{personStatus(entry.stage, entry.counts ?? {})}</span>
                      {timer && <span className="shrink-0 whitespace-nowrap tabular-nums">{timer}</span>}
                    </span>
                  )}
                </span>
                {notPrivate.has(person.slug) && (
                  <span className="shrink-0 text-xs font-medium text-warning">not private</span>
                )}
                {person.error !== null ? (
                  <AlertCircle aria-hidden="true" className="size-4 shrink-0 text-destructive-text" />
                ) : (
                  added > 0 && (
                    <span className="shrink-0 text-[13px] text-muted-foreground tabular-nums">{added} new</span>
                  )
                )}
                <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-faint-foreground lg:hidden" />
              </button>
            );
          }),
        ])}
        {shown.length === 0 && (
          <p className="px-4 py-8 text-center text-sm text-muted-foreground">No one matches “{query.trim()}”.</p>
        )}
      </div>
    </div>
  );
}
