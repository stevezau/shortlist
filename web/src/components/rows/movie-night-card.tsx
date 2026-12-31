import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { MovieNightEnds } from "@/components/rows/movie-night-ends";
import { Button } from "@/components/ui/button";
import { formatDate, joinList } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import { alsoSeeing } from "@/lib/people/user-state";
import { useDeleteCollection, useUsers } from "@/lib/queries";
import { outOfRange, type Ends, useSetMovieNightEnd } from "@/lib/rows/movie-night";
import { yearBeside } from "@/lib/title-year";
import type { Collection } from "@/lib/types";

/** On a movie night's own row page: when it is removed, changing that, and ending it now. */
export function MovieNightCard({ collection }: { collection: Collection }) {
  const navigate = useNavigate();
  const change = useSetMovieNightEnd();
  const remove = useDeleteCollection();
  const [ends, setEnds] = useState<Ends>("tonight");
  const [date, setDate] = useState("");
  const [asking, setAsking] = useState(false);
  const users = useUsers();
  const others = alsoSeeing(users.data ?? [], collection.audience_user_ids);

  return (
    <>
      <PageHeader
        title={
          <>
            <Link to="/rows" className="font-normal text-muted-foreground hover:text-foreground">
              Rows
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            {collection.name}
          </>
        }
        subtitle={
          users.data &&
          (others.length === 0
            ? "Only the people you chose can see it."
            : `The people you chose can see it. ${joinList(others.map(personName))} can too, because Shortlist can’t hide rows from ${others.length === 1 ? "that account" : "those accounts"}.`)
        }
        className="mb-2"
      />
    <section aria-labelledby="movie-night-heading" className="max-w-2xl space-y-3 rounded-xl border bg-card p-4 shadow-elevated">
      <div className="space-y-1">
        <h2 id="movie-night-heading" className="text-lg font-semibold">
          Movie night
        </h2>
        <p className="text-sm text-muted-foreground">
          Shortlist removes this row from Plex after {formatDate(collection.ends_at)}. Its people, mood and films are
          fixed.
        </p>
      </div>
      {collection.night_films.length > 0 && (
        <ul aria-label="Films" className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
          {collection.night_films.map((film) => (
            <li key={`${film.title} ${film.year ?? ""}`} className="min-w-0 [overflow-wrap:anywhere]">
              {film.title} {yearBeside(film) && <span className="text-muted-foreground">({film.year})</span>}
            </li>
          ))}
        </ul>
      )}
      <MovieNightEnds
        ends={ends}
        date={date}
        onChange={(nextEnds, nextDate) => {
          setEnds(nextEnds);
          setDate(nextDate);
        }}
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          loading={change.isPending}
          disabled={ends === "date" && outOfRange(date)}
          onClick={() => change.mutate({ id: collection.id, ends, date: ends === "date" ? date : null })}
        >
          Change when it ends
        </Button>
        {asking ? (
          <>
            <Button
              variant="destructive"
              size="sm"
              loading={remove.isPending}
              onClick={() => remove.mutate(collection.id, { onSuccess: () => navigate("/rows") })}
            >
              Remove it from Plex
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setAsking(false)}>
              Keep it
            </Button>
          </>
        ) : (
          <Button variant="ghost" size="sm" onClick={() => setAsking(true)}>
            End it now
          </Button>
        )}
      </div>
      {change.isError && <MutationAlert error={change.error} fallback="Couldn’t change when it ends. Try again." />}
      {remove.isError && <MutationAlert error={remove.error} fallback="Couldn’t end it. Try again." />}
    </section>
    </>
  );
}
