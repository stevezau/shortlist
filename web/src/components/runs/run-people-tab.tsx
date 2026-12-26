import { ArrowLeft } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router";

import { PersonList } from "@/components/runs/person-list";
import { PersonPanel } from "@/components/runs/person-panel";
import { Button } from "@/components/ui/button";
import { isHidden } from "@/lib/is-hidden";
import { personName } from "@/lib/people/user-names";
import { groupPeople, livePeople } from "@/lib/runs/run-people";
import type { RunRowGroup } from "@/lib/runs/run-rows";
import type { RunDetail, RunLogEntry } from "@/lib/types";
import { cn } from "@/lib/utils";

const PANEL_ID = "run-person";

/**
 * Everyone in the run beside one person's result. A phone shows one or the other: the list, then the person you
 * tapped. Who and which row are in the URL, so a link, a refresh and the Back button all work.
 */
export function RunPeopleTab({
  run,
  groups,
  idBySlug,
  liveLog,
  notPrivate,
}: {
  run: RunDetail;
  groups: RunRowGroup[];
  idBySlug: ReadonlyMap<string, number>;
  liveLog: RunLogEntry[];
  /** Slugs of the people this run found could see rows that are not theirs. */
  notPrivate: ReadonlySet<string>;
}) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  // Set on the step from the list to a person, so "All people" can go back over it.
  const fromList = (useLocation().state as { fromList?: boolean } | null)?.fromList === true;
  const [library, setLibrary] = useState<string | null>(null);
  const section = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const live = livePeople(run, liveLog);

  const asked = run.users.find((user) => user.slug === params.get("user"))?.slug;
  // Someone who failed, or else someone with a result. Held from the first time there is anyone to show: while a
  // run is going people move up and down the list, and the person on screen must not change with it.
  const [first, setFirst] = useState<string>();
  const top = groupPeople(run.users, undefined)[0]?.people[0]?.slug;
  if (first === undefined && top !== undefined) setFirst(top);
  const selected = run.users.find((user) => user.slug === (asked ?? first));
  const alone = run.users.length === 1;

  const go = (change: Record<string, string | null>, options: { replace: boolean; state?: unknown }) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(change)) {
      if (value === null) next.delete(key);
      else next.set(key, value);
    }
    setParams(next, options);
  };

  // Someone chosen from far down a list shows from the top. Where the list and the person take turns, focus goes with
  // whichever is on screen, and the list comes back at the person you left.
  const shown = useRef<string>(undefined);
  useEffect(() => {
    const last = shown.current;
    shown.current = asked;
    if (last === asked || !section.current || !panel.current) return;
    if (asked !== undefined) {
      if (section.current.getBoundingClientRect().top < 0) section.current.scrollIntoView?.({ block: "start" });
      // Only when what had the focus is gone: arrowing along the run's tabs also ends up here, and must stay there.
      const active = document.activeElement;
      const dropped = !active || active === document.body || list.current?.contains(active);
      if (dropped && list.current && isHidden(list.current)) panel.current.focus({ preventScroll: true });
    } else if (isHidden(panel.current)) {
      const tab = document.getElementById(`${PANEL_ID}-${last}`);
      tab?.scrollIntoView?.({ block: "center" });
      tab?.focus({ preventScroll: true });
    }
  }, [asked]);

  if (!selected) return null;
  return (
    <div
      ref={section}
      className={cn("scroll-mt-20 rounded-xl border bg-card md:scroll-mt-4", !alone && "lg:grid lg:grid-cols-[18rem_minmax(0,1fr)]")}
    >
      {!alone && (
        <div ref={list} className={cn("lg:border-r", asked !== undefined && "hidden lg:block")}>
          <div className="flex flex-col lg:sticky lg:top-4 lg:max-h-[min(calc(100dvh-2rem),46rem)]">
            <PersonList
              users={run.users}
              live={live}
              notPrivate={notPrivate}
              selected={selected.slug}
              onSelect={(slug) =>
                go({ user: slug, tab: "people" }, asked === undefined ? { replace: false, state: { fromList: true } } : { replace: true, state: { fromList } })
              }
              panelId={PANEL_ID}
            />
          </div>
        </div>
      )}
      <div
        ref={panel}
        role={alone ? undefined : "tabpanel"}
        id={PANEL_ID}
        aria-label={alone ? undefined : personName(selected)}
        tabIndex={-1}
        className={cn("min-w-0 p-4 focus-visible:ring-0 focus-visible:ring-offset-0 sm:p-6", !alone && asked === undefined && "hidden lg:block")}
      >
        {!alone && (
          <Button variant="ghost" size="sm" className="-ml-2 mb-3 lg:hidden" onClick={() => (fromList ? void navigate(-1) : go({ user: null, row: null, tab: "people" }, { replace: true }))}
          >
            <ArrowLeft aria-hidden="true" />
            All people
          </Button>
        )}
        <PersonPanel
          run={run}
          result={selected}
          groups={groups}
          liveLog={liveLog}
          started={live?.has(selected.slug) ?? false}
          userId={idBySlug.get(selected.slug)}
          row={params.get("row")}
          onRow={(slug) => go({ row: slug }, { replace: true, state: { fromList } })}
          library={library}
          onLibrary={setLibrary}
        />
      </div>
    </div>
  );
}
