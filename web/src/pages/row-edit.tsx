import { useEffect, useState } from "react";
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router";

import { QueryBoundary } from "@/components/query-boundary";
import { MovieNightCard } from "@/components/rows/movie-night-card";
import { RowEditor, type NewRowAnswers } from "@/components/rows/editor/row-editor";
import { Skeleton } from "@/components/ui/skeleton";
import { rowLanguage } from "@/lib/rows/row-language";
import { findRowTemplate, inLanguage } from "@/lib/rows/row-templates";
import { useCollections, useSettings, useUsers } from "@/lib/queries";
import { useHashScroll } from "@/lib/hooks/use-hash-scroll";

/**
 * The add/edit-a-row screen.
 *
 * `/rows/new/full?template=<id>` for the full add form (the plain `/rows/new` is the short one in `row-new.tsx`), `/rows/:id` to edit. A page rather than a
 * dialog: a modal is capped at 90% of the viewport, and that cap — not the number of settings — is what
 * forced every group of settings into a collapsed accordion, which in turn hid the warnings that
 * only matter before you save. A page shows every section at once, and makes a single section
 * linkable from anywhere else in the app (`/rows/3#schedule`).
 */
export function RowEditPage() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const collections = useCollections();
  const users = useUsers();
  const settings = useSettings();

  const isNew = id === undefined;
  const found = isNew ? findRowTemplate(params.get("template") ?? "") : undefined;
  const template = found ? inLanguage(found, rowLanguage(settings.data)) : null;
  // What the short add screen had already been told. A direct link carries none.
  const arrived = isNew ? (location.state as (NewRowAnswers & { write?: boolean }) | null) : null;
  // Kept here, because the entry's state is dropped below before the editor has loaded.
  const [writeNow] = useState(arrived?.write === true);
  const { write: writePressed = false, ...answers } = arrived ?? {};
  // One press writes one list: the browser keeps an entry's state through Back and reload.
  useEffect(() => {
    if (writePressed) navigate(`${location.pathname}${location.search}`, { replace: true, state: answers });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- replacing the entry changes `location` and clears this
  }, [writePressed]);
  // The editor's sections render behind the collections query, so the browser's own anchor jump
  // finds nothing on a cold load — `/rows/3#remove-this-row` from the Rows list would just sit at
  // the top of a very long form. Same hook, same reason, as the Settings page.
  useHashScroll(collections.isSuccess);
  // The browser keeps the last page's scroll, and "Save as a row" sits far down the Library page.
  useEffect(() => {
    if (isNew) document.documentElement.scrollTop = 0;
  }, [isNew]);

  return (
    <div className="space-y-4">
      {/* Only the collections list gates rendering. The users list feeds the audience picker and the
          reach warning, and an empty one degrades to "no audience detail" rather than blocking the
          editor — someone adding their first row has no users synced yet. */}
      <QueryBoundary
        query={collections}
        skeleton={<Skeleton className="h-96 w-full" />}
      >
        {(rows) => {
          const collection = isNew
            ? null
            : (rows.find((row) => row.id === Number(id)) ?? null);
          if (!isNew && !collection) {
            return (
              <p className="text-muted-foreground">
                That row no longer exists. It may have been deleted.
              </p>
            );
          }
          // The editor keeps the name it opens with, so it waits to know the language that name is in.
          if (template && settings.isPending) return <Skeleton className="h-96 w-full" />;
          // Its people, mood and films are fixed, so the editor would offer changes the server refuses.
          if (collection?.movie_night) return <MovieNightCard collection={collection} />;
          return (
            <RowEditor
              collection={collection}
              template={template}
              answers={answers}
              writeNow={writeNow}
              users={users.data ?? []}
              audienceState={users.isError ? "error" : users.isPending ? "loading" : "ready"}
              onRetryAudience={() => { void users.refetch(); }}
              onClose={() => navigate("/rows")}
              onRename={(proposedName, saved) =>
                collection &&
                navigate(`/rows/${collection.id}/rename`, {
                  // The proposed name is also the go-ahead: that screen starts the rename on
                  // arrival. The button is only enabled once the name has actually changed, so the
                  // click is the decision — asking again there made "Rename…" mean "open a page
                  // with a Rename button on it". A kind switch's name was saved with the switch, so
                  // that screen streams from the old title instead of saving it again.
                  state: saved
                    ? {
                        proposedName,
                        oldTemplate: saved.oldTemplate,
                        alreadySaved: true,
                      }
                    : { proposedName },
                })
              }
            />
          );
        }}
      </QueryBoundary>
    </div>
  );
}
