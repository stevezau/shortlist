import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { MovieNightEnds } from "@/components/rows/movie-night-ends";
import { Button } from "@/components/ui/button";
import { formatDate } from "@/lib/format";
import { useDeleteCollection } from "@/lib/queries";
import { outOfRange, type Ends, useSetMovieNightEnd } from "@/lib/rows/movie-night";
import type { Collection } from "@/lib/types";

/** On a movie night's own row page: when it is removed, changing that, and ending it now. */
export function MovieNightCard({ collection }: { collection: Collection }) {
  const navigate = useNavigate();
  const change = useSetMovieNightEnd();
  const remove = useDeleteCollection();
  const [ends, setEnds] = useState<Ends>("tonight");
  const [date, setDate] = useState("");
  const [asking, setAsking] = useState(false);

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
        subtitle="Only the people you chose can see it."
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
              {film.title} {film.year !== null && <span className="text-muted-foreground">({film.year})</span>}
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
