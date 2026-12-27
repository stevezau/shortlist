import { Search } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { MovieNightEnds } from "@/components/rows/movie-night-ends";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { UserAvatar } from "@/components/user-avatar";
import { apiUrl } from "@/lib/api";
import { byName, personName } from "@/lib/people/user-names";
import { useUsers } from "@/lib/queries";
import { useAgentStatus } from "@/lib/rows/agent";
import { MOOD_MAX, outOfRange, type Ends, useCreateMovieNight, usePreviewMovieNight } from "@/lib/rows/movie-night";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import { selectedClass } from "@/lib/selected";
import type { MovieNightTitle } from "@/lib/types";
import { cn } from "@/lib/utils";

/** With more people than this, the list scrolls and can be searched. */
const LONG_LIST = 12;

function heading(count: number, watchers: number): string {
  const films = count === 1 ? "1 film" : `${count} films`;
  return `${films} ${watchers === 2 ? "neither has seen" : "none of them has seen"}`;
}

/** One previewed film: its artwork from Plex with the title across the foot, and why it is here. */
function Film({ film }: { film: MovieNightTitle }) {
  const [failed, setFailed] = useState(false);
  return (
    <li className="min-w-0 space-y-1.5">
      <div className="relative aspect-[2/3] overflow-hidden rounded-lg bg-muted">
        {film.rating_key !== null && !failed && (
          <img
            src={apiUrl(`/api/picks/${film.rating_key}/poster`)}
            alt=""
            loading="lazy"
            onError={() => setFailed(true)}
            className="h-full w-full object-cover"
          />
        )}
        <p className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/85 to-transparent px-2.5 pb-2.5 pt-8 text-sm font-semibold text-white [overflow-wrap:anywhere]">
          {film.title}
        </p>
      </div>
      <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">
        {[film.reason, film.minutes ? `${film.minutes} minutes` : ""].filter(Boolean).join(", ")}
      </p>
    </li>
  );
}

/** A one-off shared row for the people watching together: who, what for and until when, then a preview. */
export function MovieNightPage() {
  const navigate = useNavigate();
  const users = useUsers();
  const agent = useAgentStatus();
  const preview = usePreviewMovieNight();
  const create = useCreateMovieNight();
  const [chosen, setChosen] = useState<number[]>([]);
  const [search, setSearch] = useState("");
  const [mood, setMood] = useState("");
  const [ends, setEnds] = useState<Ends>("tonight");
  const [date, setDate] = useState("");
  // The films on screen, which are the ones the row is made of. They stay when "Find others" finds no more.
  const [films, setFilms] = useState<MovieNightTitle[]>([]);
  // Everything "Find others" has shown, so it offers something else.
  const [seen, setSeen] = useState<number[]>([]);

  // The people Shortlist builds rows for. The server refuses anyone else.
  const people = (users.data ?? [])
    .filter(
      (user) => user.enabled && !user.departed && !user.prefs?.paused && !(user.restricted && user.restriction_profile),
    )
    .sort(byName);
  const long = people.length > LONG_LIST;
  const wanted = search.trim().toLowerCase();
  // Someone chosen stays in view whatever is searched for.
  const listed = people.filter(
    (user) => chosen.includes(user.id) || `${personName(user)} ${user.username}`.toLowerCase().includes(wanted),
  );
  // Plex shows these accounts every row: the owner leaves their sharing alone, or Plex refuses the exclude.
  const others = (users.data ?? []).filter(
    (user) =>
      !chosen.includes(user.id) &&
      !user.departed &&
      user.user_type !== "owner" &&
      (user.manage_sharing === false || user.restriction_profile === "older_kid"),
  );
  const noProvider = agent.data?.ai_ready === false;
  // A preview that found nothing: the server would refuse to make the row.
  const nothing = preview.data !== undefined && films.length === 0;
  const toFillIn =
    chosen.length < 2
      ? "Choose two or more people."
      : ends === "date" && outOfRange(date)
        ? "Pick a date in the next 30 days."
        : null;

  // A preview belongs to the people and mood it was made for.
  const reset = () => {
    preview.reset();
    setFilms([]);
    setSeen([]);
  };
  const toggle = (id: number) => {
    setChosen((now) => (now.includes(id) ? now.filter((other) => other !== id) : [...now, id]));
    reset();
  };
  const find = (skip: number[]) => {
    preview.mutate(
      { user_ids: chosen, mood: mood.trim(), skip },
      {
        onSuccess: (made) => {
          if (made.titles.length > 0) setFilms(made.titles);
          setSeen([...skip, ...made.titles.map((film) => film.tmdb_id)]);
        },
      },
    );
  };
  const submit = () => {
    create.mutate(
      {
        user_ids: chosen,
        mood: mood.trim(),
        ends,
        date: ends === "date" ? date : null,
        picks: films.map(({ tmdb_id, title, year, reason }) => ({ tmdb_id, title, year, reason })),
      },
      { onSuccess: (made) => navigate(`/rows/${made.collection_id}`) },
    );
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={
          <>
            <Link to="/rows" className="font-normal text-muted-foreground hover:text-foreground">
              Rows
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            Movie night
          </>
        }
        subtitle="A row for the people you choose, removed from Plex when it is over."
        className="mb-2"
      />

      {create.isError && <MutationAlert error={create.error} fallback="Couldn’t create this row. Try again." />}

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,9fr)_minmax(0,10fr)]">
        <section className="min-w-0 space-y-6 rounded-xl border bg-card p-4 shadow-elevated sm:p-6">
          <div className="space-y-2">
            <div className="flex items-baseline justify-between gap-3">
              <h2 className="font-medium">Who is watching</h2>
              {long && chosen.length > 0 && (
                <span className="text-sm text-muted-foreground">{chosen.length} chosen</span>
              )}
            </div>
            {long && (
              <div className="relative">
                <Search aria-hidden="true" className="absolute left-3 top-2.5 size-4 text-faint-foreground" />
                <Input
                  type="search"
                  aria-label="Find a person"
                  placeholder="Find a person…"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  className="pl-9"
                />
              </div>
            )}
            {users.isPending ? (
              <Skeleton className="h-12 w-full" />
            ) : users.isError ? (
              <p role="alert" className="text-sm text-destructive-text">
                Couldn’t load your users.{" "}
                <button type="button" className="underline underline-offset-2" onClick={() => void users.refetch()}>
                  Try again
                </button>
              </p>
            ) : (
              <ul
                aria-label="Who is watching"
                className={cn("flex flex-wrap gap-2.5", long && "max-h-80 overflow-y-auto p-1")}
              >
                {listed.map((user) => (
                  <li key={user.id} className="max-w-full">
                    <button
                      type="button"
                      aria-pressed={chosen.includes(user.id)}
                      onClick={() => toggle(user.id)}
                      className={cn(
                        "flex max-w-full items-center gap-2.5 rounded-full border py-1.5 pl-2 pr-4 hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        chosen.includes(user.id) && selectedClass,
                      )}
                    >
                      <UserAvatar userId={user.id} name={personName(user)} size="md" />
                      <span className="min-w-0 truncate">{personName(user)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {people.length > 0 && listed.length === 0 && (
              <p className="text-sm text-muted-foreground">Nobody matches. Clear the search to see everyone.</p>
            )}
            {others.length > 0 && (
              <p className="text-sm text-muted-foreground">
                {others.map(personName).join(", ")} may see this row too, because Shortlist can’t hide rows from{" "}
                {others.length === 1 ? "that account" : "those accounts"}.
              </p>
            )}
          </div>

          <div className="space-y-2">
            <label htmlFor="movie-night-mood" className="block font-medium">
              What are you in the mood for?
            </label>
            <Input
              id="movie-night-mood"
              value={mood}
              maxLength={MOOD_MAX}
              disabled={noProvider}
              placeholder="Something funny, under 2 hours"
              aria-describedby={noProvider ? "movie-night-mood-needs" : undefined}
              onChange={(event) => {
                setMood(event.target.value);
                reset();
              }}
            />
            {noProvider && (
              <p id="movie-night-mood-needs" className="text-sm text-muted-foreground">
                This needs an AI provider.{" "}
                <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2 hover:text-foreground">
                  Add one in Settings
                </Link>
                .
              </p>
            )}
          </div>

          <div className="space-y-2">
            <h2 className="font-medium">Show the row until</h2>
            <MovieNightEnds
              ends={ends}
              date={date}
              onChange={(nextEnds, nextDate) => {
                setEnds(nextEnds);
                setDate(nextDate);
              }}
            />
            <p className="text-sm text-muted-foreground">Then Shortlist removes it from Plex.</p>
          </div>
        </section>

        <section aria-label="Preview" className="min-w-0 space-y-4 rounded-xl border bg-card p-4 shadow-elevated sm:p-6">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 space-y-1">
              <h2 className="text-lg font-semibold">
                {films.length > 0 ? heading(films.length, chosen.length) : "Preview"}
              </h2>
              <p className="text-sm text-muted-foreground">Nothing is written to Plex until you create the row.</p>
            </div>
            <Button variant="outline" loading={preview.isPending} disabled={chosen.length < 2} onClick={() => find(seen)}>
              {seen.length > 0 ? "Find others" : "Preview"}
            </Button>
          </div>
          {toFillIn && <p className="text-sm text-muted-foreground">{toFillIn}</p>}
          {preview.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              Checking what everyone has seen. This can take a minute.
            </p>
          )}
          {preview.isError && (
            <MutationAlert error={preview.error} fallback="Couldn’t look for films. Try again." />
          )}
          {preview.data?.message && (
            <p role="status" className="text-sm text-warning">
              {preview.data.message}
            </p>
          )}
          {films.length > 0 && (
            <ul aria-label="Films" className="grid grid-cols-2 gap-3.5 sm:grid-cols-4">
              {films.map((film) => (
                <Film key={film.tmdb_id} film={film} />
              ))}
            </ul>
          )}
          <div className="flex flex-wrap items-center justify-end gap-3 border-t pt-4">
            <Button onClick={submit} loading={create.isPending} disabled={toFillIn !== null || nothing || preview.isPending}>
              Create row
            </Button>
          </div>
        </section>
      </div>
    </div>
  );
}
