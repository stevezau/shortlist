import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";

import { HistoryMixField, HISTORY_MIX_HELP, type HistoryMix } from "@/components/fields/history-mix-field";
import { MutationAlert } from "@/components/mutation-alert";
import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { RecentCountField } from "@/components/fields/recent-count-field";
import { RowSizeField } from "@/components/fields/row-size-field";
import { SaveStatus } from "@/components/save-status";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { GroupedPicks } from "@/components/user-detail/grouped-picks";
import { HistoryMixView } from "@/components/user-detail/history-mix-view";
import { useAutosave } from "@/lib/autosave";
import { emptyRowText, missingMediaText } from "@/lib/people/empty-row";
import { mixModeLine } from "@/lib/rows/history-mix";
import { LIBRARY_NAME } from "@/lib/placeholders";
import { resolveRowName } from "@/lib/runs/run-rows";
import { queryKeys, useSetUserRowOverride, useSettings, useUserRows } from "@/lib/queries";
import type { RowOverridePatch, User, UserRow } from "@/lib/types";
import { personName, rowUserName } from "@/lib/people/user-names";
import { plural } from "@/lib/format";
import { cn } from "@/lib/utils";
import { userState } from "@/lib/people/user-state";

/** The library, only where the row's name doesn't already say it. */
function libraryNote(row: UserRow): string {
  return row.library && !row.name.includes(LIBRARY_NAME) ? row.library : "";
}

/** The title an owner reads for one of a person's rows, as Plex has it: this library and this person's lead seed
 *  where they exist, plain words where the row has built nothing yet. */
function personRowName(row: UserRow, person: string): string {
  const topSeed = row.picks.find((pick) => pick.seed_title)?.seed_title ?? undefined;
  return resolveRowName(row.name, { library: row.library || undefined, topSeed, user: person });
}

/** Unsaved edits to one person's override. A missing key is a field the owner has not touched. */
interface OverrideDraft {
  size?: string;
  recent?: string;
  mix?: HistoryMix | null;
}

/** The PUT for a draft: only the drafted fields, because the server writes just what it receives. */
function draftPatch({ size, recent, mix }: OverrideDraft): RowOverridePatch {
  const patch: RowOverridePatch = {};
  if (size !== undefined) patch.row_size = size === "default" ? null : Number(size);
  if (recent !== undefined) patch.recent_count = recent === "default" ? null : Number(recent);
  if (mix !== undefined) {
    patch.favourite_count = mix?.favourites ?? null;
    patch.older_count = mix?.older ?? null;
  }
  return patch;
}

/** The draft less what a save confirmed. A field edited again while that save ran stays drafted. */
function withoutSaved(draft: OverrideDraft, sent: OverrideDraft): OverrideDraft {
  const fields = Object.keys(draft) as (keyof OverrideDraft)[];
  return Object.fromEntries(
    fields
      .filter((field) => JSON.stringify(draft[field]) !== JSON.stringify(sent[field]))
      .map((field) => [field, draft[field]]),
  );
}

/** One of a person's rows: its live picks, and a per-person customization drawer. */
function UserRowCard({ user, name, row }: { user: User; name: string; row: UserRow }) {
  const userId = user.id;
  const queryClient = useQueryClient();
  const settings = useSettings();
  // Two mutations on purpose: the mute switch and the drawer fail independently, and a failed mute
  // must never be reported (or hidden) as a failed customization.
  const mute = useSetUserRowOverride(userId);
  const save = useSetUserRowOverride(userId);
  const [open, setOpen] = useState(false);
  // Only what the owner has changed here and no save has confirmed yet. Everything else is read from
  // the server, because a row in two libraries has two cards editing one override: a card that held a
  // copy of all of it would write its stale values back over the other card's save.
  const [draft, setDraft] = useState<OverrideDraft>({});
  const [showMix, setShowMix] = useState(false);
  const [saved, setSaved] = useState(false);

  // Muted is what the SERVER says, with the in-flight value laid over it only while the PUT is
  // actually in flight. This card is a privacy claim: an optimistic local flag meant a rejected
  // mute left it reading "muted", dimmed, switch off — while Plex was still delivering that row to
  // the person. On failure it now snaps back to the truth, and says so.
  const muted =
    (mute.isPending ? mute.variables?.patch.muted : undefined) ?? row.muted;

  const savedSize = row.override.row_size ? String(row.override.row_size) : "default";
  const savedRecent = row.override.recent_count ? String(row.override.recent_count) : "default";
  // null = follow the row's mix. Both counts are stored together, so the pair is all-or-nothing.
  const savedMix =
    row.override.favourite_count !== null && row.override.older_count !== null
      ? { favourites: row.override.favourite_count, older: row.override.older_count }
      : null;
  const size = draft.size ?? savedSize;
  const recent = draft.recent ?? savedRecent;
  const mix = draft.mix === undefined ? savedMix : draft.mix;
  const edit = (change: OverrideDraft) => setDraft((current) => ({ ...current, ...change }));

  // This person's override if they have one, else the row's own size. The ceiling, not a count.
  const configuredSize = row.override.row_size ?? row.size;

  // The mute sends ONLY {muted} so it can never persist a half-changed size (the server writes just
  // the fields it receives).
  const setMuted = (nextMuted: boolean) =>
    mute.mutate({
      collectionId: row.collection_id,
      patch: { muted: nextMuted },
    });

  // The drawer auto-saves like every other section of the app, so collapsing it ("Hide
  // customization", which sounds harmless) or walking away can't silently discard an edit. Every
  // unsaved edit rides the one PUT; "default" clears that field's override back to the row's own
  // setting.
  const retrySave = useAutosave(draft, () => {
    // A confirmed save empties the draft, which is a change too: there is nothing left to send.
    if (Object.keys(draft).length === 0) return;
    setSaved(false);
    const patch = draftPatch(draft);
    save.mutate(
      { collectionId: row.collection_id, patch },
      {
        onSuccess: () => {
          setSaved(true);
          // The server took these, so both cards read them even if the refetch behind the save
          // failed. Only then can the draft go without the old values coming back on screen.
          queryClient.setQueryData<UserRow[]>(queryKeys.userRows(userId), (rows) =>
            rows?.map((other) =>
              other.collection_id === row.collection_id
                ? { ...other, override: { ...other.override, ...patch } }
                : other,
            ),
          );
          setDraft((current) => withoutSaved(current, draft));
        },
      },
    );
  });

  const mixCounts = mix ?? { favourites: row.favourite_count, older: row.older_count };
  const mixInUse = mixCounts.favourites > 0 || mixCounts.older > 0;

  return (
    <li className="space-y-4 px-4 py-4 sm:px-6">
      <div className={cn("flex items-start justify-between gap-3", muted && "opacity-60")}>
        <div className="min-w-0">
          <p className="break-words font-medium">
            {personRowName(row, rowUserName(user))}
            {libraryNote(row) && <span className="ml-2 font-normal text-muted-foreground">{libraryNote(row)}</span>}
          </p>
          {/* The configured size is a CEILING: a short row says what it got out of what it allows.

              `picks.length <= configuredSize` is the load-bearing half. `picks` came from the LAST RUN
              and `configuredSize` is the setting as it stands now, so lowering the size refetches this
              row immediately and would otherwise read "15 of 5 titles" until the next run. */}
          <p className="text-sm text-muted-foreground tabular-nums">
            {!muted && row.picks.length > 0 && row.picks.length <= configuredSize
              ? row.picks.length === configuredSize
                ? plural(configuredSize, "title")
                : `${row.picks.length} of ${configuredSize} titles`
              : `up to ${configuredSize} titles`}
          </p>
        </div>
        <label className="flex shrink-0 items-center gap-2 text-sm text-muted-foreground">
          {muted && "Off for them"}
          <Switch
            checked={!muted}
            onCheckedChange={(on) => setMuted(!on)}
            aria-label={`Show ${personRowName(row, rowUserName(user))} for this person`}
          />
        </label>
      </div>

        {/* Always visible — never inside the collapsed drawer. A rejected mute is a privacy fact
            about what this person can still see, so it can't be hidden behind a disclosure. */}
        {mute.isError && (
          <MutationAlert
            error={mute.error}
            lead={
              row.muted
                ? `“${row.name}” is still muted for this person.`
                : `“${row.name}” is still showing for this person.`
            }
            fallback="Couldn’t change that. Try again."
            onRetry={() => {
              const last = mute.variables;
              if (last) mute.mutate(last);
            }}
          />
        )}

        {!muted &&
          (row.picks.length > 0 ? (
            <GroupedPicks picks={row.picks} collapseAfter={10} />
          ) : (
            <p className="text-sm text-muted-foreground">
              {row.empty_reason
                ? emptyRowText(row.empty_reason, name)
                : "No picks yet. Use Run now above, or wait for the next run."}
            </p>
          ))}

        {!muted && row.missing_media && (
          <p className="text-sm text-muted-foreground">{missingMediaText(row.missing_media, name)}</p>
        )}

        {!muted && mixInUse && (
          <div className="space-y-2">
            <Button
              variant="outline"
              size="sm"
              aria-expanded={showMix}
              onClick={() => setShowMix((v) => !v)}
            >
              {showMix ? "Hide this week’s mix" : "Show this week’s mix"}
            </Button>
            {showMix && (
              <HistoryMixView user={user} collectionId={row.collection_id} sectionKey={row.section_key} />
            )}
          </div>
        )}

        <div>
          {/* The save state lives OUTSIDE the drawer: an auto-save can land (or fail) after the
              drawer is collapsed, and a failure hidden behind a disclosure isn't a failure shown. */}
          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="ghost"
              size="sm"
              className="-ml-3"
              onClick={() => setOpen((v) => !v)}
              aria-expanded={open}
            >
              {open ? "Hide customization" : "Customize for this person"}
            </Button>
            <SaveStatus
              isPending={save.isPending}
              isError={save.isError}
              error={save.error}
              saved={saved}
              onRetry={retrySave}
              fallback="Couldn’t save this person’s customization. Try again."
            />
          </div>

          {open && (
            <div className="mt-3 space-y-4">
              <div className="space-y-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <Switch
                    checked={size !== "default"}
                    onCheckedChange={(on) =>
                      edit({ size: on ? String(row.size) : "default" })
                    }
                  />
                  Custom row size for this person
                </label>
                {size === "default" ? (
                  <p className="text-sm text-muted-foreground">
                    Using this row&rsquo;s size ({row.size} titles).
                  </p>
                ) : (
                  <RowSizeField
                    value={Number(size)}
                    onChange={(next) => edit({ size: String(next) })}
                    max={row.max_size}
                    label="Titles for this person"
                  />
                )}
              </div>

              <div className="space-y-2 border-t pt-4">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <Switch
                    checked={recent !== "default"}
                    onCheckedChange={(on) =>
                      edit({ recent: on ? String(row.recent_count) : "default" })
                    }
                  />
                  Custom watch-history depth for this person
                </label>
                <p className="text-sm text-muted-foreground">
                  How many of this person&rsquo;s most recent watches the AI
                  web-search source looks up for this row (one cached search
                  each). Only affects rows using AI web search.
                </p>
                {recent === "default" ? (
                  <p className="text-sm text-muted-foreground">
                    Using this row&rsquo;s depth ({row.recent_count} recent
                    watches).
                  </p>
                ) : (
                  <RecentCountField
                    value={Number(recent)}
                    onChange={(next) => edit({ recent: String(next) })}
                    label="Recent watches for this person"
                  />
                )}
              </div>

              <div className="space-y-2 border-t pt-4">
                <p className="text-sm text-muted-foreground">{HISTORY_MIX_HELP}</p>
                <HistoryMixField
                  value={mix}
                  onChange={(next) => edit({ mix: next })}
                  inherited={{
                    prefix: "Row default",
                    mix: { favourites: row.favourite_count, older: row.older_count },
                  }}
                  modeLine={mixModeLine(settings.data)}
                />
              </div>
            </div>
          )}
        </div>
    </li>
  );
}

/**
 * An Off person's rows: listed, but plainly not applying. Their switches are shown off and locked,
 * because nothing new is built for them and these controls would otherwise claim it is. A row still
 * on Plex (it has live picks) keeps showing them: Off stops new rows, it does not take the old ones down.
 */
function OffRowsList({ user, rows, name }: { user: User; rows: UserRow[]; name: string }) {
  return (
    <Card>
      <ul className="divide-y">
        {rows.map((row) => (
          <li key={`${row.collection_id}-${row.section_key}`} className="space-y-3 px-4 py-4 sm:px-6">
            <div className="flex items-center justify-between gap-4 opacity-60">
              <p className="min-w-0 break-words font-medium text-muted-foreground">
                {personRowName(row, rowUserName(user))}
                {libraryNote(row) && <span className="ml-2 font-normal">{libraryNote(row)}</span>}
              </p>
              <Switch
                checked={false}
                disabled
                aria-label={`${personRowName(row, rowUserName(user))} does not apply while ${name} is off`}
              />
            </div>
            {row.picks.length > 0 && <GroupedPicks picks={row.picks} collapseAfter={10} />}
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** All the rows that reach one user, each with its picks and per-person customization. */
export function UserRowsSection({ user }: { user: User }) {
  const query = useUserRows(user.id);
  const off = userState(user) === "off";
  const name = personName(user);
  return (
    <QueryBoundary
      query={query}
      skeleton={<Skeleton className="h-40 w-full" />}
      isEmpty={(rows) => rows.length === 0}
      empty={
        <EmptyState
          title="No personal rows for this person"
          hint="No per-person row includes them. Add them to a row’s audience on the Rows page. Shared rows are not listed here."
          action={
            <Button asChild variant="outline" size="sm">
              <Link to="/rows">Go to Rows</Link>
            </Button>
          }
        />
      }
    >
      {(rows) =>
        off ? (
          <OffRowsList user={user} rows={rows} name={name} />
        ) : (
          <Card>
            <ul className="divide-y">
              {rows.map((row) => (
                <UserRowCard key={`${row.collection_id}-${row.section_key}`} user={user} name={name} row={row} />
              ))}
            </ul>
          </Card>
        )
      }
    </QueryBoundary>
  );
}
