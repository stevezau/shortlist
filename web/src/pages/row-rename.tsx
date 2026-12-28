import { Check, Clock, Loader2, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import { people, plural } from "@/lib/format";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { AiNameChoice } from "@/components/rows/ai/ai-name-choice";
import { ReadableRowName } from "@/components/rows/readable-row-name";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ProgressBar } from "@/components/ui/progress-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { apiErrorMessage, streamRename, type RenameEvent } from "@/lib/api";
import { ROW_NAME_MAX } from "@/lib/constants";
import { toInput } from "@/lib/rows/collections";
import { TOP_SEED } from "@/lib/placeholders";
import {
  useCollections,
  useLibraries,
  useRefreshRowsAndSettings,
  useSaveCollection,
  useSettings,
  useUsers,
} from "@/lib/queries";
import { maxSeedsSeed } from "@/lib/rows/row-globals";
import { profileBlocksRows } from "@/lib/people/user-state";
import { effectiveMaxSeeds, hasAiList, namedRowSeeds } from "@/lib/rows/row-kinds";
import { useAiNames } from "@/lib/rows/themes";
import type { Collection, CollectionBody, User } from "@/lib/types";

/**
 * How many people this row is built for: its audience, less anyone switched off, gone from the server or
 * whose Plex profile blocks rows. It is the most a rename can reach — someone with too little history may have no collection
 * yet — and the stream's own total says how many were renamed in the end.
 */
function renameReach(collection: Collection, users: User[]): number {
  const live = users.filter((user) => user.enabled && !user.departed && !profileBlocksRows(user));
  if (collection.audience === "everyone") return live.length;
  const audience = new Set(collection.audience_user_ids);
  return live.filter((user) => audience.has(user.id)).length;
}

function reachSentence(collection: Collection, reach: number): string {
  if (reach === 0) return "Nobody enabled has this row yet, so only its name changes.";
  const who = people(reach);
  return collection.build === "shared"
    ? `Renames this shared row, seen by ${who}.`
    : `Renames this row for ${who}.`;
}

/**
 * Why a `{top_seed}` name won't tell the whole story, or nothing when it will: the row is built from
 * more watches than the title can name.
 */
function TopSeedNote({ collection }: { collection: Collection }) {
  const settings = useSettings();
  // A row without its own count inherits the server's, so say nothing until that is known.
  if (collection.max_seeds == null && !settings.data) return null;
  const watches = effectiveMaxSeeds(toInput(collection), { globalMaxSeeds: maxSeedsSeed(settings.data) });
  if (watches <= namedRowSeeds(collection.media)) return null;
  return (
    <p className="rounded-md bg-muted/60 p-3 text-xs text-muted-foreground">
      {TOP_SEED} names one title, but picks mix their last {watches} watches; the name shows the latest.
    </p>
  );
}

/**
 * Where the rename has got to. `starting` is the save sent on arrival, `saving` the one sent from the
 * form, so only the latter keeps the form on screen.
 */
type Phase = "form" | "starting" | "saving" | "streaming" | "queued" | "done" | "failed";

export function RowRenamePage() {
  const { id } = useParams();
  const collectionId = Number(id);
  const save = useSaveCollection<CollectionBody>();
  const refresh = useRefreshRowsAndSettings();
  const collections = useCollections();
  const collection = collections.data?.find((c) => c.id === collectionId);
  const aiNames = useAiNames({ themed: collection !== undefined && hasAiList(collection), mode: collection?.theme_mode });
  const users = useUsers();
  const libraries = useLibraries();
  const location = useLocation();
  const navigate = useNavigate();
  // Copied once per visit: the rename consumes the history entry's state (below), and the page goes on
  // needing what it said.
  const [arrival] = useState(
    () =>
      location.state as {
        proposedName?: string;
        /** With `alreadySaved`: the title the collections on Plex still carry. */
        oldTemplate?: string;
        /** The editor saved this name already, with the kind switch that needed it. */
        alreadySaved?: boolean;
      } | null,
  );

  // Arriving WITH a proposed name means the editor's Rename button sent us, and that click was the
  // decision — it is only enabled once the name actually differs from the saved one, and it sits
  // under a paragraph saying what renaming does. Asking again on arrival made the button mean
  // "go to a page where you can press rename", which is not what it says.
  //
  // Arriving with NO state is the row card's menu item or the bare address, where nothing has been
  // decided yet: they get the form.
  const autoStart = !!arrival?.proposedName?.trim();
  const [phase, setPhase] = useState<Phase>(autoStart ? "starting" : "form");
  const [newNameDraft, setNewName] = useState<string | null>(
    // Carried from the editor when you typed a name there, so you don't retype it.
    arrival?.proposedName ||
      collection?.name_template ||
      collection?.name ||
      null,
  );
  const newName = newNameDraft ?? (collection?.name_template || collection?.name || "");

  const [events, setEvents] = useState<RenameEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [queuedMessage, setQueuedMessage] = useState<string | null>(null);
  // What the last stream was asked to do. Its name is already saved, so Try again asks the same of
  // Plex without going back through the save, which would lose the title Plex still shows.
  const [streamed, setStreamed] = useState<{ name: string; from: string } | null>(null);
  const logRef = useRef<HTMLDivElement>(null);

  async function startRename(name: string, from: string) {
    setStreamed({ name, from });
    setEvents([]);
    setError(null);
    setPhase("streaming");
    try {
      let stopped = false;
      await streamRename(collectionId, { name_template: name, old_template: from }, (event) => {
        // Only an error about the whole rename stops it. One person's refusal is theirs: the server
        // carries on with everyone else, and stopping here hid every rename that followed it.
        if (event.queued) {
          stopped = true;
          setQueuedMessage(event.error ?? null);
          setPhase("queued");
          return false;
        }
        if (event.error && !event.user) {
          stopped = true;
          setError(event.error);
          setPhase("failed");
          return false;
        }
        setEvents((prev) => [...prev, event]);
        if (event.done) setPhase("done");
      });
      if (!stopped) setPhase("done");
    } catch (e) {
      setError(apiErrorMessage(e, "Couldn’t finish the rename. Try again."));
      setPhase("failed");
    } finally {
      refresh();
    }
  }

  // Start as soon as the collection has loaded. `handleSubmit`, NOT `startRename`: the name still
  // has to be SAVED before it is applied to Plex. `startRename("", prev)` would stream a rename
  // to the name already on record, because nothing on the way here has saved the new one.
  //
  // Guarded by a ref rather than by `phase`/`events`, so a re-render between the click and the
  // first streamed event cannot start a second rename over the top of the first.
  const started = useRef(false);
  useEffect(() => {
    if (autoStart && collection && !started.current) {
      started.current = true;
      // One click, one rename. The browser keeps an entry's state through Back, Forward and reload, so
      // left in place a later visit would save this name over a newer one and retitle the row again.
      navigate(location.pathname, { replace: true, state: null });
      handleSubmit();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- handleSubmit is recreated every render and replacing the entry changes `location`; the started ref runs this once
  }, [autoStart, collection]);

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [events]);

  const results = events.filter((e) => e.user && !e.done);
  const refused = results.filter((e) => e.error);
  const nextRun = results.filter((e) => !e.error && e.next_run);
  const doneEvent = events.find((e) => e.done);
  const running = phase === "streaming";
  // Only with a row in hand: "Renaming" above "That row no longer exists" would claim work.
  const renaming = !!collection && (phase === "starting" || phase === "saving" || running);

  async function handleSubmit() {
    if (!collection) return;
    setError(null);
    // A kind switch saved the new name together with the settings that needed it (a season name the
    // API refuses once the row follows no season can't be saved first and renamed after). The row on
    // record is already renamed, so only the stream is left, from the title Plex still shows.
    if (arrival?.alreadySaved && arrival.oldTemplate) {
      startRename(newName, arrival.oldTemplate);
      return;
    }
    const prev = collection.name_template || collection.name;
    setPhase((current) => (current === "form" ? "saving" : current));
    try {
      await save.mutateAsync({
        id: collection.id,
        body: {
          name: newName,
          name_template: newName,
          // This page streams the rename itself below. Without this the PATCH also renamed
          // everything inline, so the stream found nothing left to do and told the owner "renamed
          // 0 collections" straight after a rename that had in fact rewritten every one.
          defer_rename: true,
        },
      });
      startRename(newName, prev);
    } catch (e) {
      // Back to the form, typed name and all, so a refused name can be changed and sent again.
      setError(apiErrorMessage(e, "Couldn’t save the new name. Try again."));
      setPhase("form");
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        className="mb-0"
        title={
          <>
            <Link to="/rows" className="font-normal text-muted-foreground hover:text-foreground">
              Rows
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            {renaming ? "Renaming " : "Rename "}
            {collection?.name ? (
              <ReadableRowName row={collection} libraries={libraries.data} className="" />
            ) : (
              "row"
            )}
          </>
        }
        subtitle={
          renaming
            ? "Renaming this row on Plex for every person who has it."
            : "This renames the row on Plex for every person who has it."
        }
      />

      {/* Loading, a failed fetch, and "the URL names a row that does not exist" all fell through
          this `collection &&` guard and rendered the header above a blank space — no skeleton, no
          error, no "that row is gone". Three answers, one silence. */}
      {collections.isPending && (
        <div className="max-w-md space-y-3">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-32" />
        </div>
      )}
      {collections.isError && !collection && (
        <div className="max-w-md space-y-2">
          <p className="text-sm text-destructive-text" role="alert">
            Couldn&rsquo;t load this row.
          </p>
          <Button variant="outline" onClick={() => collections.refetch()}>
            Try again
          </Button>
        </div>
      )}
      {collections.isSuccess && !collection && (
        <div className="max-w-md space-y-2">
          <p className="text-sm text-muted-foreground">
            That row no longer exists.
          </p>
          <Button variant="outline" asChild>
            <Link to="/rows">Back to rows</Link>
          </Button>
        </div>
      )}
      {(phase === "form" || phase === "saving") && collection && (
        <div className="max-w-md space-y-3">
          <div className="space-y-2">
            {aiNames ? (
              <AiNameChoice value={newName} onChange={setNewName} names={aiNames} />
            ) : (
              <>
                <Label htmlFor="rename-input">New name</Label>
                <Input
                  id="rename-input"
                  value={newName}
                  maxLength={ROW_NAME_MAX}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g. ✨ {library_name} Picked for You"
                />
                <p className="text-xs text-muted-foreground">
                  {"{library_name}"}: the library. {"{user}"}: the person. {"{top_seed}"}: their latest watch.
                </p>
              </>
            )}
            {newName.includes(TOP_SEED) && <TopSeedNote collection={collection} />}
          </div>
          {/* The reach comes before the button, and the button waits for it: a rename retitles a
              collection on every account that has this row, so the number is the decision. */}
          {users.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              Counting the people this row reaches…
            </p>
          )}
          {users.isError && (
            <MutationAlert
              error={users.error}
              lead="Rename stays locked until this count loads."
              fallback="Couldn’t count the people this row reaches. Try again."
              onRetry={() => void users.refetch()}
              retryDisabled={users.isFetching}
            />
          )}
          {users.data && (
            <p className="text-sm font-medium">{reachSentence(collection, renameReach(collection, users.data))}</p>
          )}
          <Button
            loading={phase === "saving"}
            disabled={!newName.trim() || !users.isSuccess}
            onClick={handleSubmit}
          >
            Rename on Plex
          </Button>
        </div>
      )}

      {running && (
        <ProgressBar
          done={results.length}
          total={undefined}
          label="Renaming rows"
        />
      )}

      {error && (
        <div
          role="alert"
          className="space-y-1 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive-text"
        >
          {/* The editor already saved the name, so "Rename" failing here is not "nothing happened":
              the row carries its new name, and its next delivery retitles the collections. */}
          {arrival?.alreadySaved && (
            <p className="font-medium">
              {
                "Saved. Plex hasn’t been renamed yet; it will be at the next run."
              }
            </p>
          )}
          <p>{error}</p>
          {phase === "failed" && streamed && (
            <Button variant="outline" size="sm" onClick={() => void startRename(streamed.name, streamed.from)}>
              <RefreshCw aria-hidden="true" />
              Try again
            </Button>
          )}
        </div>
      )}

      {queuedMessage && (
        <p role="status" className="rounded-lg border bg-muted/60 p-4 text-sm">
          {queuedMessage}
        </p>
      )}

      {doneEvent && !error && (
        <div className="flex items-center gap-2 rounded-lg border bg-success/10 p-4 text-sm text-success">
          <Check className="h-4 w-4" aria-hidden="true" />
          <span>
            Renamed {plural(doneEvent.total ?? 0, "row")} on Plex.
            {nextRun.length > 0 &&
              ` ${nextRun.length} take${nextRun.length === 1 ? "s" : ""} the new name at this row's next run.`}
            {refused.length > 0 && ` ${refused.length} could not be renamed.`}
          </span>
        </div>
      )}

      {/* Only with something in it: an empty bordered box draws as a stray rule. */}
      {(results.length > 0 || running || (!error && doneEvent)) && (
        <div
          ref={logRef}
          className="max-h-[28rem] overflow-y-auto rounded-lg border bg-background"
        >
          {results.length === 0 && running && (
            <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              Starting rename…
            </div>
          )}
          {results.length === 0 && !running && !error && doneEvent && (
            <p className="p-4 text-sm text-muted-foreground">
              Nothing to rename. Every row already has the right title.
            </p>
          )}
          {results.length > 0 && (
            <ul aria-label="Rename results">
              {results.map((e, i) => (
                <li
                  key={i}
                  className="flex min-w-0 flex-wrap items-center gap-3 border-b px-4 py-2 text-sm [overflow-wrap:anywhere] last:border-b-0"
                >
                  {e.error ? (
                    <X
                      className="h-3.5 w-3.5 shrink-0 text-destructive-text"
                      aria-hidden="true"
                    />
                  ) : e.next_run ? (
                    <Clock
                      className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
                      aria-hidden="true"
                    />
                  ) : (
                    <Check
                      className="h-3.5 w-3.5 shrink-0 text-success"
                      aria-hidden="true"
                    />
                  )}
                  {e.error ? (
                    <span className="text-destructive-text">
                      {e.display_name ? `${e.display_name}: ` : ""}
                      {e.error}
                    </span>
                  ) : (
                    <>
                      <span className="font-medium">
                        {e.display_name || e.user}
                      </span>
                      <span className="text-muted-foreground">
                        {e.next_run
                          ? `takes “${e.new}” at this row's next run`
                          : `${e.old} → ${e.new}`}
                      </span>
                    </>
                  )}
                  {(e.libraries?.length || e.library) && (
                    <Badge variant="secondary" className="ml-auto max-w-full whitespace-normal">
                      {e.libraries?.join(", ") || e.library}
                    </Badge>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
