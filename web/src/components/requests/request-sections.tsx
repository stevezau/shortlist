import { RotateCcw, Send, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { SafeModeNotice } from "@/components/safe-mode-notice";
import {
  NoMatches,
  PendingRow,
  RejectedRow,
  SentRow,
  SETTINGS_LINK,
} from "@/components/requests/request-parts";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { settingBool, settingString } from "@/lib/format";
import { SEND_BATCH, skippedLines } from "@/lib/requests/request-batches";
import { type ArrView, requestReadiness } from "@/lib/requests/requests";
import type { BatchedSend, BatchSendProgress } from "@/lib/hooks/use-batched-send";
import type {
  useClearRequests,
  useRequestAgain,
  useDeleteRequests,
  useRejectRequests,
  useRestoreRequests,
  useSendRequests} from "@/lib/queries";
import {
  useAcquisitionClaims,
  useReleaseAcquisitionClaim,
  useSettings,
} from "@/lib/queries";
import type { RequestCandidate, Settings } from "@/lib/types";
import type { DisplayNameLookup } from "@/lib/people/user-names";
import { cn } from "@/lib/utils";

type SendMutation = ReturnType<typeof useSendRequests>;
type RejectMutation = ReturnType<typeof useRejectRequests>;
type DeleteMutation = ReturnType<typeof useDeleteRequests>;
type RestoreMutation = ReturnType<typeof useRestoreRequests>;
type ClearMutation = ReturnType<typeof useClearRequests>;
type AgainMutation = ReturnType<typeof useRequestAgain>;

/** What a failed action here says when the server sent no reason of its own. */
const ACTION_FAILED = "That didn't go through. Check the server log and try again.";

function autoSendWords(settings: Settings): string {
  // Auto-send covers what rows find; a Watchlist title follows its own setting.
  const watchlists = settingString(settings, "requests.watchlist_mode", "off");
  if (settingBool(settings, "requests.auto_send")) {
    return watchlists === "wait"
      ? "Auto-send is on for titles your rows find. Watchlist titles wait for you"
      : "Auto-send is on";
  }
  if (watchlists === "send_all") return "What people add to their Watchlist is sent. You approve the rest";
  if (watchlists === "send_suggested") {
    return "Suggested titles people add to their Watchlist are sent. You approve the rest";
  }
  return "Auto-send is off, so you approve each one";
}

/** The one-line "where requests go" note under the page header. */
export function SendingSummary() {
  const settings = useSettings().data;
  if (!settings) return null;
  return (
    <p className="mb-5 text-[13px] text-muted-foreground">
      {settingBool(settings, "requests.enabled")
        ? `Sends to ${requestReadiness(settings).target === "overseerr" ? "Overseerr" : "Radarr (movies) and Sonarr (shows)"}. ${autoSendWords(settings)}.`
        : "Sending is disabled."}{" "}
      <Link className="text-foreground underline underline-offset-2" to={SETTINGS_LINK}>
        Settings &rarr;
      </Link>
    </p>
  );
}

function progressLine({ done, total, sent, running, stopped, error }: BatchSendProgress): string {
  const counts = `${done.toLocaleString()} of ${total.toLocaleString()} done`;
  if (!running && stopped) return `Stopped. ${counts}, ${sent.toLocaleString()} sent. The rest are still on the list.`;
  if (!running && error != null) return `${counts}. The next batch failed. The rest are still on the list, so you can send them from there.`;
  return `${counts}, ${sent.toLocaleString()} sent.`;
}

/** Sends the server could not confirm, listed until the owner has checked the destination and allows a retry. */
export function AcquisitionClaims() {
  const claimsQuery = useAcquisitionClaims();
  const releaseClaim = useReleaseAcquisitionClaim();
  // A failed read is shown: this is the only screen for these sends, and they stay blocked until reviewed.
  if (claimsQuery.isError && !claimsQuery.data)
    return (
      <div className="mb-5">
        <ErrorState error={claimsQuery.error} onRetry={() => void claimsQuery.refetch()} />
      </div>
    );
  if (!claimsQuery.data || claimsQuery.data.items.length === 0) return null;
  return (
    <section className="mb-5 rounded-lg border border-warning/50 bg-warning/5 px-4 py-4 sm:px-5" aria-labelledby="acquisition-recovery-title">
      <h2 id="acquisition-recovery-title" className="font-semibold">Sends we couldn&rsquo;t confirm</h2>
      <p className="mt-1 text-sm text-muted-foreground">Check whether each title arrived in Radarr, Sonarr or Overseerr, and allow a retry only if it didn&rsquo;t.</p>
      <div className="mt-3 divide-y rounded-md border bg-card">
        {claimsQuery.data.items.map((claim) => (
          <div key={claim.id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-3">
            <div className="min-w-0">
              <p className="font-medium">{claim.title}</p>
              <p className="text-xs text-muted-foreground">{claim.destination}</p>
            </div>
            <Button
              variant="outline"
              size="sm"
              loading={releaseClaim.isPending && releaseClaim.variables?.id === claim.id}
              disabled={releaseClaim.isPending}
              onClick={() =>
                releaseClaim.mutate({ id: claim.id, reviewToken: claim.review_token, expectedStatus: "outcome_unknown" })
              }
            >
              Allow retry
            </Button>
          </div>
        ))}
      </div>
      {releaseClaim.isError && (
        <MutationAlert
          className="mt-3"
          error={releaseClaim.error}
          fallback="Could not allow a retry. Check the destination again."
        />
      )}
    </section>
  );
}

/** What the inbox says when nothing is on file: requests off, or switched on with nothing waiting. */
export function RequestsEmptyState({ requestsEnabled, autoSend }: { requestsEnabled: boolean; autoSend: boolean }) {
  return (
    requestsEnabled ? (
      <EmptyState
        title="Nothing waiting"
        hint={
          autoSend
            ? "Picks your library doesn't have land here after a run. The strongest are sent for you."
            : "Picks your library doesn't have land here after a run. Nothing is sent without you."
        }
        action={
          <Button asChild variant="outline" size="sm">
            <Link to={SETTINGS_LINK}>
              Go to Settings &rarr; Requests
            </Link>
          </Button>
        }
      />
    ) : (
      // An empty state's job is to say what to do next, not to restate the page subtitle
      // directly above it or re-introduce the feature the reader just read about.
      <EmptyState
        title="Requests are off"
        hint="Turn on Find missing titles and they start collecting here. You can then let people ask for them too, by email or in Plex."
        action={
          <Button asChild variant="outline" size="sm">
            <Link to={SETTINGS_LINK}>
              Go to Settings &rarr; Requests
            </Link>
          </Button>
        }
      />
    )
  );
}

/** What each list of undecided titles calls them, as in "3 suggested". */
const LIST_WORDS = { waiting: "waiting", asked: "asked for", suggested: "suggested" } as const;

/** A tab of titles the owner has not decided on: the select-all bar, the actions, and one page of rows. */
export function WaitingSection({
  list,
  suggestions,
  onSeeSuggestions,
  items,
  total,
  filtered,
  selected,
  selectedPending,
  allChecked,
  requestsEnabled,
  busy,
  viaSeerr,
  globalTag,
  preferredLanguages,
  languageModeOn,
  arrView,
  nameOf,
  send,
  batch,
  reject,
  del,
  toggle,
  toggleAll,
  selectAllMatching,
  selectingAll,
  selectAllError,
  act,
  decide,
  clearSelection,
}: {
  /** Every waiting title, or, while people can ask on their Watchlists, what they asked for or the rest. */
  list: keyof typeof LIST_WORDS;
  /** How many titles are on the Suggested tab. */
  suggestions: number;
  onSeeSuggestions: () => void;
  /** The page on screen. */
  items: RequestCandidate[];
  /** Every title of this list the filters match, across pages. */
  total: number;
  /** Whether a filter is narrowing the tab, which decides between "nothing waiting" and "nothing matches". */
  filtered: boolean;
  selected: Set<number>;
  /** Every ticked id, on this page or another. */
  selectedPending: number[];
  /** Whether every row on this page is ticked. */
  allChecked: boolean;
  requestsEnabled: boolean;
  busy: boolean;
  viaSeerr: boolean;
  globalTag: string;
  preferredLanguages: string[];
  languageModeOn: boolean;
  arrView: (item: RequestCandidate) => ArrView;
  nameOf: DisplayNameLookup;
  send: SendMutation;
  batch: BatchedSend;
  reject: RejectMutation;
  del: DeleteMutation;
  toggle: (id: number) => void;
  toggleAll: () => void;
  selectAllMatching: () => void;
  selectingAll: boolean;
  selectAllError: unknown;
  act: (mutate: () => void) => void;
  decide: (id: number, mutate: () => void) => void;
  clearSelection: () => void;
}) {
  const [confirmingSend, setConfirmingSend] = useState(false);
  const progress = batch.progress;
  const words = LIST_WORDS[list];
  const skippedNotes = [...new Set([...skippedLines(send.data?.outcomes), ...(progress?.skipped ?? [])])];
  if (total === 0 && !filtered && !progress) {
    return list === "asked" ? (
      <EmptyState
        title="Nobody is waiting on you"
        hint="A title shows up here when someone adds it to their Plex Watchlist."
        action={
          suggestions > 0 && (
            <Button variant="outline" size="sm" onClick={onSeeSuggestions}>
              {suggestions === 1 ? "See the suggested title" : `See ${suggestions.toLocaleString()} suggested titles`}
            </Button>
          )
        }
      />
    ) : (
      <EmptyState
        title={list === "suggested" ? "No suggestions" : "Nothing waiting"}
        hint="Titles your library doesn’t have show up here after the next run."
      />
    );
  }
  const everyTitleSelected = selectedPending.length === total && total > items.length;
  const offerSelectAll = allChecked && total > items.length && !everyTitleSelected;
  const count = selectedPending.length.toLocaleString();
  // Not `plural()`, which would drop the thousands separator `count` keeps.
  const titleNoun = selectedPending.length === 1 ? "title" : "titles";
  const sendSelected = () => {
    if (selectedPending.length > SEND_BATCH) setConfirmingSend(true);
    else act(() => send.mutate({ ids: selectedPending }));
  };
  return (
    <section className={cn("space-y-3", selectedPending.length > 0 && "pb-24")}>
      {list === "suggested" && (
        <p className="text-sm text-muted-foreground">
          Shortlist found these for people. Nobody has asked for them yet.
        </p>
      )}
      {/* The action bar. Quiet until something is ticked, then it lights up and says
          what it will act on. Reject-vs-Dismiss is spelled out in each row's ⋯ menu,
          where the choice is made one title at a time. */}
      <div
        className={cn(
          "flex flex-wrap items-center gap-x-3 gap-y-2 px-1 py-2",
          selectedPending.length > 0
            ? "rounded-lg border border-border-strong bg-elevated px-3"
            : "",
        )}
      >
        <label className="flex min-h-6 cursor-pointer items-center gap-2 text-sm font-medium">
          <input
            type="checkbox"
            checked={allChecked}
            // Some ticked but not all: a half-tick, so "3 selected" beside an empty
            // box does not read as nothing selected.
            ref={(box) => {
              if (box) box.indeterminate = selectedPending.length > 0 && !allChecked;
            }}
            disabled={!requestsEnabled}
            onChange={toggleAll}
            className="h-4 w-4 accent-primary disabled:cursor-not-allowed disabled:opacity-50"
          />
          {`${total.toLocaleString()} ${words}`}
        </label>
        {/* Send first, and separated: it is the reason the page exists, and the
            page's one filled amber control. Named, because the cards carry their
            own Send and Reject — this group acts on the ticked rows. */}
        <div
          role="group"
          aria-label="Actions for the selected titles"
          // Once something is ticked the actions float at the bottom of the screen, so they stay in
          // reach however far down a long queue the ticked rows are.
          className={
            selectedPending.length > 0
              ? "fixed bottom-4 left-4 right-4 z-20 mx-auto flex max-w-3xl flex-wrap items-center gap-3 rounded-xl border border-border-strong bg-elevated px-4 py-3 shadow-elevated md:left-[calc(var(--sidebar-width)+1rem)] md:right-8"
              : "hidden"
          }
        >
          <span className="text-sm font-medium">
            {count} selected
          </span>
          <span
            aria-hidden="true"
            className="mx-1 h-5 w-px bg-border"
          />
          <Button
            size="sm"
            loading={send.isPending}
            disabled={
              !requestsEnabled ||
              selectedPending.length === 0 ||
              busy
            }
            onClick={sendSelected}
            title={`Ask ${viaSeerr ? "Overseerr" : "Radarr or Sonarr"} for the selected titles now.`}
          >
            {!send.isPending && <Send aria-hidden="true" />}
            Send {count}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={
              !requestsEnabled ||
              selectedPending.length === 0 ||
              busy
            }
            onClick={() =>
              act(() => reject.mutate(selectedPending))
            }
            title="Never ask for these again. Allow them again in Rejected."
          >
            <X aria-hidden="true" />
            Reject
          </Button>
          {/* Most suggestions are listed because people are shown them, and stay until they no longer are. One a run
              found has Dismiss in its own menu. */}
          {list !== "suggested" && (
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              disabled={
                !requestsEnabled ||
                selectedPending.length === 0 ||
                busy
              }
              onClick={() =>
                act(() => del.mutate(selectedPending))
              }
              title="Take these off the list for now. If a later run turns one up again, it comes back."
            >
              <Trash2 aria-hidden="true" />
              Dismiss
            </Button>
          )}
        </div>
        {selectedPending.length > 0 && (
          <Button
            variant="ghost"
            size="sm"
            onClick={clearSelection}
          >
            Clear selection
          </Button>
        )}
      </div>

      {offerSelectAll && (
        <p className="px-1 text-sm text-muted-foreground">
          {`All ${items.length.toLocaleString()} titles on this page are selected. `}
          <button
            type="button"
            onClick={selectAllMatching}
            disabled={selectingAll}
            className="underline underline-offset-4 hover:text-foreground disabled:opacity-50"
          >
            {`Select all ${total.toLocaleString()} titles`}
          </button>
        </p>
      )}
      {everyTitleSelected && (
        <p className="px-1 text-sm text-muted-foreground">
          {`All ${total.toLocaleString()} titles are selected.`}
        </p>
      )}
      {progress && (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-lg border bg-card px-3 py-2 text-sm">
          <span>{progressLine(progress)}</span>
          {progress.running ? (
            <Button variant="outline" size="sm" onClick={batch.stop}>
              Stop
            </Button>
          ) : (
            <Button variant="ghost" size="sm" onClick={batch.dismiss}>
              Hide
            </Button>
          )}
        </div>
      )}
      {(send.data?.dry_run || progress?.dryRun) && <SafeModeNotice outcome="sent" />}
      {skippedNotes.length > 0 && (
        <ul role="status" className="space-y-1 px-1 text-sm text-muted-foreground">
          {skippedNotes.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {progress && !progress.running && progress.error != null && (
        <MutationAlert error={progress.error} fallback={ACTION_FAILED} />
      )}

      {(send.isError || reject.isError || del.isError || selectAllError != null) && (
        <MutationAlert error={send.error ?? reject.error ?? del.error ?? selectAllError} fallback={ACTION_FAILED} />
      )}

      {items.length > 0 ? (
        <div className="divide-y divide-border rounded-xl border bg-card shadow-elevated">
          {items.map((item) => (
            <PendingRow
              key={item.id}
              item={item}
              suggested={list === "suggested"}
              viaSeerr={viaSeerr}
              checked={selected.has(item.id)}
              onToggle={toggle}
              globalTag={globalTag}
              preferredLanguages={preferredLanguages}
              languageModeOn={languageModeOn}
              disabled={!requestsEnabled}
              arrView={arrView(item)}
              nameOf={nameOf}
              busy={busy}
              // `decide`, not `act`: a per-row decision must not clear a batch
              // the owner had half-assembled in the checkboxes.
              onSend={(id) =>
                decide(id, () => send.mutate({ ids: [id] }))
              }
              onDelete={(id) =>
                decide(id, () => del.mutate([id]))
              }
              onReject={(id) =>
                decide(id, () => reject.mutate([id]))
              }
              sending={
                send.isPending &&
                send.variables?.ids?.length === 1 &&
                send.variables.ids[0] === item.id
              }
            />
          ))}
        </div>
      ) : (
        // Filtered down to nothing — say so, or the queue reads as empty when
        // titles are one click away.
        <NoMatches label={words} />
      )}
      <Dialog open={confirmingSend} onOpenChange={setConfirmingSend}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{`Send ${count} ${titleNoun}?`}</DialogTitle>
            <DialogDescription>
              {`This asks ${viaSeerr ? "Overseerr" : "Radarr or Sonarr"} for ${count} ${titleNoun}, ${SEND_BATCH} at a time. Stop ends it after the batch in progress. Titles not yet sent stay on the list. Leaving this page ends the sending.`}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmingSend(false)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                setConfirmingSend(false);
                act(() => void batch.start(selectedPending));
              }}
            >
              {`Send ${count}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}

/** The Sent tab: the send log, with its clear actions. */
export function SentSection({
  items,
  total,
  filtered,
  onClearAll,
  viaSeerr,
  radarrUrl,
  sonarrUrl,
  overseerrUrl,
  clear,
  again,
  busy,
  arrView,
  nameOf,
}: {
  /** The page on screen. */
  items: RequestCandidate[];
  /** Every sent title the filters match, across pages. */
  total: number;
  filtered: boolean;
  /** Clears every sent title the filters match, not only this page. */
  onClearAll: () => void;
  viaSeerr: boolean;
  radarrUrl: string;
  sonarrUrl: string;
  overseerrUrl: string;
  clear: ClearMutation;
  again: AgainMutation;
  busy: boolean;
  arrView: (item: RequestCandidate) => ArrView;
  nameOf: DisplayNameLookup;
}) {
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-medium text-muted-foreground">
          Sent to {viaSeerr ? "Overseerr" : "Radarr & Sonarr"}
        </h2>
        {total > 0 && (
          <Button
            variant="outline"
            size="sm"
            loading={clear.isPending}
            disabled={busy}
            onClick={onClearAll}
            title={`Clears every title the filters match from the log. The titles stay in ${viaSeerr ? "Overseerr" : "Radarr or Sonarr"} and won't be asked for again.`}
          >
            {!clear.isPending && (
              <Trash2 aria-hidden="true" />
            )}
            Clear all ({total.toLocaleString()})
          </Button>
        )}
      </div>
      {clear.isError && (
        <MutationAlert error={clear.error} fallback={ACTION_FAILED} />
      )}
      {again.isError && (
        <MutationAlert error={again.error} fallback={ACTION_FAILED} />
      )}
      {items.length > 0 ? (
        <div className="divide-y divide-border rounded-xl border bg-card shadow-elevated">
          {items.map((item) => (
            <SentRow
              key={item.id}
              item={item}
              radarrUrl={radarrUrl}
              sonarrUrl={sonarrUrl}
              overseerrUrl={overseerrUrl}
              viaSeerr={viaSeerr}
              onClear={(id) => clear.mutate([id])}
              clearing={clear.isPending}
              onRequestAgain={(id) => again.mutate(id)}
              requestingAgain={again.isPending}
              arrView={arrView(item)}
              nameOf={nameOf}
            />
          ))}
        </div>
      ) : filtered ? (
        // Sent titles may be on file, the filters just hide them all — saying
        // "nothing sent yet" here would be plainly false.
        <NoMatches label="sent" />
      ) : (
        <p className="rounded-lg border border-dashed p-3 text-sm text-muted-foreground">
          Nothing sent yet. Every title that goes out is logged here.
        </p>
      )}
    </section>
  );
}

/** The Rejected tab: blocked titles, with the way back. */
export function RejectedSection({
  items,
  total,
  onAllowAll,
  restore,
  busy,
  nameOf,
}: {
  /** The page on screen. */
  items: RequestCandidate[];
  /** Every rejected title the filters match, across pages. */
  total: number;
  /** Allows every rejected title the filters match, not only this page. */
  onAllowAll: () => void;
  restore: RestoreMutation;
  busy: boolean;
  nameOf: DisplayNameLookup;
}) {
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          These are never suggested or requested.{" "}
          <strong className="font-medium text-foreground">
            Allow again
          </strong>{" "}
          puts one back on the list.
        </p>
        {total > 0 && (
          <Button
            variant="outline"
            size="sm"
            loading={restore.isPending}
            disabled={busy}
            onClick={onAllowAll}
          >
            {!restore.isPending && (
              <RotateCcw aria-hidden="true" />
            )}
            Allow all again ({total.toLocaleString()})
          </Button>
        )}
      </div>
      {restore.isError && (
        <MutationAlert error={restore.error} fallback={ACTION_FAILED} />
      )}
      {items.length > 0 ? (
        <div className="divide-y divide-border rounded-xl border bg-card shadow-elevated">
          {items.map((item) => (
            <RejectedRow
              key={item.id}
              item={item}
              onAllowAgain={(id) => restore.mutate([id])}
              disabled={busy}
              nameOf={nameOf}
            />
          ))}
        </div>
      ) : (
        <NoMatches label="rejected" />
      )}
    </section>
  );
}
