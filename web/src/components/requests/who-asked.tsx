import { useState } from "react";
import { Link } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { QueryBoundary } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { RequestsSkeleton } from "@/components/requests/request-parts";
import { WatchlistsUnread } from "@/components/requests/watchlists-unread";
import { formatDate } from "@/lib/format";
import { useRequestsAsked } from "@/lib/queries";
import { yearBeside } from "@/lib/title-year";
import type { RequestsAsked } from "@/lib/types";

type Period = "30" | "90" | "all";
type Person = RequestsAsked["people"][number];
type Title = RequestsAsked["latest"][number];
// `Pick`, not `Omit`: the response types allow extra keys, which `Omit` would widen every figure to.
type Counts = Pick<Person, "shown" | "added" | "in_library" | "watched">;

const PERIODS: { value: Period; label: string }[] = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "all", label: "All time" },
];
const DAYS = { "30": 30, "90": 90, all: null } as const;

const STATE_WORDS: Record<Title["state"], string> = {
  in_library: "In your library",
  sent: "Sent",
  rejected: "Rejected",
  waiting: "Waiting",
  in_app: "Already requested",
  removed: "Removed from Watchlist",
  "": "",
};
const AFTER_WORDS = { email: "after an email", trailer: "after seeing it in Plex" } as const;

/** The four figures, for everyone or for one person. "In your library" is left out when it is unknown. */
function Figures({ of, className }: { of: Counts; className: string }) {
  const figures: [string, number | null][] = [
    ["Shown", of.shown],
    ["Added to a Watchlist", of.added],
    ["In your library", of.in_library],
    ["Watched", of.watched],
  ];
  return (
    <p className={`flex flex-wrap gap-x-4 gap-y-1 ${className}`}>
      {figures.map(([label, value]) =>
        value === null ? null : (
          <span key={label}>
            {label} <span className="font-semibold tabular-nums text-foreground">{value.toLocaleString()}</span>
          </span>
        ),
      )}
    </p>
  );
}

/** People listed before "Show all": a server can have dozens, and the latest adds are below them. */
const PEOPLE_FIRST = 10;

function People({ people }: { people: Person[] }) {
  const [all, setAll] = useState(false);
  const listed = all ? people : people.slice(0, PEOPLE_FIRST);
  return (
    <section className="space-y-2">
      <h2 className="font-medium">People</h2>
      <ul className="divide-y rounded-lg border bg-card">
        {listed.map((person) => (
          <li
            key={person.user_id}
            className="flex flex-col gap-1 px-4 py-3 text-sm md:flex-row md:items-center md:justify-between md:gap-4"
          >
            <Link
              to={`/users/${person.user_id}`}
              className="min-w-0 self-start break-words font-medium underline-offset-4 hover:underline md:self-auto"
            >
              {person.name}
            </Link>
            <Figures of={person} className="text-muted-foreground md:justify-end" />
          </li>
        ))}
      </ul>
      {people.length > PEOPLE_FIRST && (
        <Button variant="ghost" size="sm" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${people.length} people`}
        </Button>
      )}
    </section>
  );
}

function Latest({ titles }: { titles: Title[] }) {
  return (
    <section className="space-y-2">
      <h2 className="font-medium">Latest</h2>
      <ul className="divide-y rounded-lg border bg-card">
        {titles.map((title) => (
          <li
            key={`${title.user_id}-${title.media}-${title.tmdb_id}`}
            className="flex flex-col gap-1 px-4 py-3 text-sm md:flex-row md:items-center md:justify-between md:gap-4"
          >
            <div className="min-w-0">
              <p className="break-words font-semibold">
                {title.title}
                {yearBeside(title) ? <span className="font-normal text-muted-foreground"> ({title.year})</span> : null}
              </p>
              <p className="break-words text-muted-foreground">{title.name}</p>
            </div>
            <p className="flex shrink-0 flex-wrap gap-x-4 gap-y-1 text-muted-foreground md:justify-end">
              <span>{formatDate(title.added_at, { dateOnly: true })}</span>
              {title.after && <span>{AFTER_WORDS[title.after]}</span>}
              {title.state && <span className="text-foreground">{STATE_WORDS[title.state]}</span>}
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Nobody({ watchlistsOff, ever }: { watchlistsOff: boolean; ever: boolean }) {
  return (
    <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
      {watchlistsOff ? (
        <>
          Shortlist isn’t reading Watchlists. Turn on Watchlist requests in{" "}
          <Link to="/settings/requests#watchlist-requests" className="text-foreground underline underline-offset-4">
            Settings, Requests, Basics
          </Link>
          .
        </>
      ) : ever ? (
        "Nobody has added a title yet. When someone adds one to their Plex Watchlist, it shows here."
      ) : (
        "Nobody added a title to their Plex Watchlist in this time."
      )}
    </p>
  );
}

/** The "Who asked" tab: what people added to their Plex Watchlist, and what they were shown first. */
export function WhoAsked({ watchlistsOff }: { watchlistsOff: boolean }) {
  const [period, setPeriod] = useState<Period>("30");
  const query = useRequestsAsked(DAYS[period]);
  return (
    <div className="space-y-5">
      <Segmented ariaLabel="Period" value={period} options={PERIODS} onChange={setPeriod} joined />
      <QueryBoundary query={query} skeleton={<RequestsSkeleton />}>
        {({ totals, people, latest }) => {
          const after = totals.added_after_shown;
          return (
            <div className="space-y-5">
              {(totals.shown > 0 || totals.added > 0) && (
                <div className="space-y-1 text-sm text-muted-foreground">
                  <Figures of={totals} className="" />
                  <p>Titles already on a Watchlist when Shortlist first read it aren’t counted.</p>
                  {after > 0 && (
                    <p>
                      {after.toLocaleString()} of the {totals.added.toLocaleString()} {after === 1 ? "was" : "were"}{" "}
                      added after an email or the Titles to ask for row.
                    </p>
                  )}
                </div>
              )}
              {people.length > 0 && <People people={people} />}
              {latest.length > 0 ? <Latest titles={latest} /> : <Nobody watchlistsOff={watchlistsOff} ever={period === "all"} />}
            </div>
          );
        }}
      </QueryBoundary>
      <WatchlistsUnread />
    </div>
  );
}
