import { useQuery } from "@tanstack/react-query";
import { Search, SearchX } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router";

import { Segmented } from "@/components/fields/segmented";
import { Titles, TitlesLoading } from "@/components/library/library-titles";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { TitlePoster } from "@/components/title-poster";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { MEDIA_OPTIONS, type Media } from "@/lib/library-media";
import { parseLike, withYear } from "@/lib/library-titles";
import { queryKeys } from "@/lib/queries";
import type { LibraryMatch } from "@/lib/types";

/** The API's limit on a search. */
const NAME_MAX = 300;

const plain = (title: string) => title.toLowerCase().replace(/^(the|an?) /, "").trim();

/** What a name typed can mean: the one title called that, or the ones to choose from. */
function choices(name: string, named: LibraryMatch[], close: LibraryMatch[]): LibraryMatch[] {
  const typed = name.toLowerCase();
  // "Heat" is Heat before it is The Heat.
  const same = named.filter((title) => title.title.toLowerCase() === typed || withYear(title).toLowerCase() === typed);
  const exact = same.length > 0 ? same : named.filter((title) => plain(title.title) === plain(name));
  return exact.length === 1 ? exact : [...named, ...close];
}

/** Name a title you own and see the ones closest to it. The name, the title picked and the kind live in the address. */
export function SimilarTitles() {
  const [params, setParams] = useSearchParams();
  const { state } = useLocation();
  const name = params.get("title") ?? "";
  const picked = parseLike(params.get("to"));
  const pickedName = params.get("as") ?? "this title";
  const chosen = params.get("media");
  const media: Media = chosen === "movie" || chosen === "show" ? chosen : "both";
  const only = media === "both" ? null : media;
  const change = (values: Record<string, string>) =>
    setParams(
      (current) => {
        const out = new URLSearchParams(current);
        for (const [key, value] of Object.entries(values)) {
          if (value) out.set(key, value);
          else out.delete(key);
        }
        return out;
      },
      { state },
    );

  const names = useQuery({
    // The title it starts from may be of the other kind, so films or shows is not asked for here.
    queryKey: queryKeys.libraryFound(`named ${name}`, null, {}),
    queryFn: () => api.searchLibraryTitles(name, null, {}),
    enabled: name !== "" && picked === null,
  });
  const offered = names.data ? choices(name, names.data.named, names.data.close) : [];
  const sole = offered.length === 1 ? offered[0] : undefined;
  const to = picked ?? (sole ? { of: sole.media, id: sole.tmdb_id } : null);
  const toName = picked ? pickedName : sole ? withYear(sole) : "";
  const alike = useQuery({
    queryKey: queryKeys.libraryFound(`like ${to?.of}-${to?.id}`, only, {}),
    queryFn: () => api.getAlikeTitles(to?.of ?? "movie", to?.id ?? 0, only, {}),
    enabled: to !== null,
  });

  const heading = useRef<HTMLHeadingElement>(null);
  const pressed = useRef(false);
  const pick = (title: LibraryMatch) => {
    pressed.current = true;
    change({ title: title.title, to: `${title.media}-${title.tmdb_id}`, as: withYear(title) });
  };
  const at = params.get("to");
  useEffect(() => {
    // The button pressed is gone with the old list.
    if (at && pressed.current) heading.current?.focus();
    pressed.current = false;
  }, [at]);

  const missing = names.data !== undefined && !to && offered.length === 0;
  // Said only when there are titles to look at: the empty states speak for themselves.
  const outcome =
    !to && offered.length > 1
      ? `${offered.length} titles have that name. Choose one.`
      : to && alike.data?.found.length
        ? `${plural(alike.data.found.length, "title")} closest to ${toName}`
        : "";
  const busy = names.isFetching || alike.isFetching;
  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">
        Name a film or show you own, and see what else you own that is closest to it.
      </p>
      <NameForm
        name={name}
        busy={busy}
        onFind={(next) => {
          if (next === name && !picked) void (to ? alike.refetch() : names.refetch());
          else change({ title: next, to: "", as: "" });
        }}
      />
      <Segmented
        ariaLabel="Films or shows"
        joined
        value={media}
        options={MEDIA_OPTIONS}
        onChange={(next) => change({ media: next === "both" ? "" : next })}
      />
      {/* Always mounted: screen readers miss a live region that arrives with its text. */}
      <p role="status" className="sr-only">
        {outcome}
      </p>
      {names.isError && <ErrorState error={names.error} onRetry={() => void names.refetch()} />}
      {missing && (
        <EmptyState icon={SearchX} title={`You have no title called “${name}”.`} hint="Name one that is in your libraries." />
      )}
      {!to && offered.length > 1 && <WhichOne titles={offered} onPick={pick} />}
      {to && (
        <div className="space-y-3">
          <h2
            ref={heading}
            tabIndex={-1}
            className="scroll-mt-32 text-lg font-semibold [overflow-wrap:anywhere] focus:outline-none md:scroll-mt-20"
          >
            Closest to {toName}
          </h2>
          {alike.isPending ? (
            <TitlesLoading />
          ) : alike.data === undefined ? (
            <ErrorState error={alike.error} onRetry={() => void alike.refetch()} />
          ) : alike.data.found.length === 0 ? (
            <EmptyState
              icon={SearchX}
              title="Nothing in your library is like it."
              hint={only ? "Try films and shows together." : "Try another title."}
            />
          ) : (
            <Titles heading={null} titles={alike.data.found} onMoreLike={pick} />
          )}
        </div>
      )}
      {name && names.isPending && !to && <TitlesLoading />}
    </div>
  );
}

function NameForm({ name, busy, onFind }: { name: string; busy: boolean; onFind: (name: string) => void }) {
  const [text, setText] = useState(name);
  // Going back, forward or on to another title changes the name under the form.
  const [shown, setShown] = useState(name);
  if (shown !== name) {
    setShown(name);
    setText(name);
  }
  const box = useRef<HTMLInputElement>(null);
  return (
    <form
      role="search"
      className="flex flex-col gap-2 sm:flex-row"
      onSubmit={(event) => {
        event.preventDefault();
        const next = text.trim();
        if (next) onFind(next);
        else box.current?.focus();
      }}
    >
      <div className="relative min-w-0 flex-1">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute left-3.5 top-1/2 size-5 -translate-y-1/2 text-muted-foreground"
        />
        <Input
          ref={box}
          type="search"
          value={text}
          aria-label="A title you own"
          placeholder="A title you own"
          maxLength={NAME_MAX}
          className="h-12 bg-card pl-11 text-base"
          onChange={(event) => setText(event.target.value)}
        />
      </div>
      <Button type="submit" loading={busy} className="h-12 px-6">
        Find similar
      </Button>
    </form>
  );
}

function WhichOne({ titles, onPick }: { titles: LibraryMatch[]; onPick: (title: LibraryMatch) => void }) {
  return (
    <section className="space-y-3" aria-labelledby="which-title">
      <h2 id="which-title" className="text-lg font-semibold">
        Which one?
      </h2>
      <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {titles.map((title) => (
          <li key={`${title.media}-${title.tmdb_id}`} className="min-w-0">
            <Button
              type="button"
              variant="outline"
              className="h-auto w-full justify-start gap-3 whitespace-normal p-2 text-left [overflow-wrap:anywhere]"
              onClick={() => onPick(title)}
            >
              <TitlePoster ratingKey={title.rating_key} className="h-[60px] w-[40px] sm:h-[60px] sm:w-[40px]" />
              <span className="min-w-0">
                <span className="block">{withYear(title)}</span>
                <span className="block text-xs font-normal text-muted-foreground">
                  {title.media === "movie" ? "Film" : "Show"}
                </span>
              </span>
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
