import { SearchX, X } from "lucide-react";
import { useNavigate } from "react-router";

import { Titles, TitlesLoading } from "@/components/library/library-titles";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { plural } from "@/lib/format";
import type { AiSearch } from "@/lib/library-ai";
import type { Media } from "@/lib/library-media";
import { withYear } from "@/lib/library-titles";
import { useLibraryStatus } from "@/lib/queries";
import type { LibraryFound, LibraryMatch } from "@/lib/types";

const keyOf = (title: LibraryMatch) => `${title.media}-${title.tmdb_id}`;

export function Results({
  found,
  words,
  media,
  filtered,
  alike,
  request,
  ai,
  onMoreLike,
  onLook,
}: {
  found: LibraryFound;
  words: string;
  media: Media;
  filtered: boolean;
  alike: boolean;
  /** The search in words, for an AI row. */
  request: string;
  ai: AiSearch;
  onMoreLike: (title: LibraryMatch) => void;
  /** Start the longer AI search, where there is an AI to do it. */
  onLook?: () => void;
}) {
  const navigate = useNavigate();
  const status = useLibraryStatus(true, () => false).data;
  const alikeTo = found.alike_to;
  const likeness = alikeTo ? (found.alike ?? []) : [];
  const read = ai.answer;
  const none = found.named.length + found.close.length + likeness.length + found.found.length === 0;
  if (none && ai.reading) {
    return (
      <div className="space-y-6">
        <AiNote ai={ai} none />
        <TitlesLoading />
      </div>
    );
  }
  if (none && !read?.found.length) {
    const hint = !filtered ? "Try other words." : words ? "Try other words or fewer filters." : "Try fewer filters.";
    return (
      <div className="space-y-6">
        <AiNote ai={ai} none />
        <EmptyState
          icon={SearchX}
          title="Nothing in your library matches."
          hint={hint}
          action={
            onLook && (
              <Button type="button" variant="outline" onClick={onLook}>
                Look further
              </Button>
            )
          }
        />
      </div>
    );
  }
  // Beside the first heading, whichever list that is.
  const makeRow = !alike && words && (
    <Button
      type="button"
      variant="outline"
      onClick={() =>
        void navigate("/rows/new/full?template=ai-agent", {
          state: { agent_prompt: request, ...(media === "both" ? {} : { media }) },
        })
      }
    >
      Make an AI row from this
    </Button>
  );
  const { named, close } = found;
  if (read && read.found.length > 0) {
    const shown = new Set([...named, ...close].map(keyOf));
    const best = read.found.filter((title) => !shown.has(keyOf(title)));
    return (
      <div className="space-y-6">
        <p role="status" className="sr-only">
          Showing what your AI found.
        </p>
        {named.length > 0 && (
          <Titles heading={`Titles named “${words}”`} action={makeRow} titles={named} onMoreLike={onMoreLike} />
        )}
        {close.length > 0 && (
          <Titles
            heading={`Titles spelled like “${words}”`}
            action={named.length === 0 && makeRow}
            titles={close}
            onMoreLike={onMoreLike}
          />
        )}
        {best.length > 0 && (
          <Titles heading="Best matches" action={shown.size === 0 && makeRow} titles={best} onMoreLike={onMoreLike} />
        )}
      </div>
    );
  }
  // "funny, without Up" is a search for "funny", so that is what the names were matched on.
  const searched = found.understood?.words ?? words;
  return (
    <div className="space-y-6">
      <AiNote ai={ai} />
      {named.length > 0 && (
        <Titles heading={`Titles named “${searched}”`} action={makeRow} titles={named} onMoreLike={onMoreLike} />
      )}
      {close.length > 0 && (
        <Titles
          heading={`Titles spelled like “${searched}”`}
          action={named.length === 0 && makeRow}
          titles={close}
          onMoreLike={onMoreLike}
        />
      )}
      {alikeTo && likeness.length > 0 && (
        <Titles
          heading={`Titles like ${withYear(alikeTo)}`}
          action={named.length + close.length === 0 && makeRow}
          titles={likeness}
          onMoreLike={onMoreLike}
        />
      )}
      {found.found.length > 0 && (
        <Titles
          heading={
            alike || found.how === "filters"
              ? null
              : found.how === "words"
                ? "Titles with those words"
                : "Closest matches"
          }
          action={named.length + close.length + likeness.length === 0 && makeRow}
          titles={found.found}
          onMoreLike={onMoreLike}
        >
          {found.total != null && (
            <p className="text-sm text-muted-foreground">
              {found.total > found.found.length
                ? `The first ${found.found.length} of ${found.total.toLocaleString()} titles. Add a filter to narrow them down.`
                : plural(found.total, "title")}
            </p>
          )}
          {found.how === "words" && status?.enabled && status.ready < status.titles && (
            <p className="text-sm text-muted-foreground">Search by description starts once your titles are read.</p>
          )}
        </Titles>
      )}
    </div>
  );
}

/** What the AI is doing about a search while the quick results are the ones on screen. */
function AiNote({ ai, none = false }: { ai: AiSearch; /** There are no quick results. */ none?: boolean }) {
  const quick = none ? "" : " These are the quick results.";
  if (ai.error) {
    return (
      <MutationAlert
        error={ai.error}
        fallback="Your AI couldn’t read this search."
        lead={quick.trim() || undefined}
        onRetry={ai.retry}
      />
    );
  }
  const says = ai.reading
    ? `Your AI is reading this search.${quick}`
    : ai.answer && !none
      ? `Your AI found nothing that fits all of this.${quick}`
      : "";
  return (
    <p role="status" className="text-sm text-muted-foreground empty:hidden">
      {says}
    </p>
  );
}

/** What the search was read as, each part a button that takes it off. */
export function Tags({ tags }: { tags: { name: string; onTakeOff: () => void }[] }) {
  if (tags.length === 0) return null;
  return (
    <ul aria-label="What this search was read as" className="flex flex-wrap gap-2">
      {tags.map(({ name, onTakeOff }, index) => (
        <li key={index} className="min-w-0">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="h-auto min-h-8 whitespace-normal rounded-full text-left font-normal [overflow-wrap:anywhere]"
            aria-label={`Take off ${name}`}
            onClick={onTakeOff}
          >
            {name}
            <X aria-hidden="true" />
          </Button>
        </li>
      ))}
    </ul>
  );
}
