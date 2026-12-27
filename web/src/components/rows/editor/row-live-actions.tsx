import { TextCursorInput } from "lucide-react";
import { Link } from "react-router";

import { builtAt } from "@/components/rows/row-facts";
import { RowEnableToggle } from "@/components/rows/row-enable-toggle";
import { RowRunAction } from "@/components/rows/row-run-action";
import { Button } from "@/components/ui/button";
import type { Collection, RowEffectiveness } from "@/lib/types";

/** When the row last built, and whether anyone watched what it delivered. */
function HistoryLine({
  data,
  state,
  onRetry,
  counted,
  awaitingList,
}: {
  /** An AI agent row that has no list yet, whose first one Run now makes. */
  awaitingList: boolean;
  /** False for a trailer row: its clips aren't the titles, so a watch count says nothing. */
  counted: boolean;
  data: RowEffectiveness | undefined;
  state: "loading" | "error" | "ready";
  onRetry: () => void;
}) {
  if (state === "loading") return <span>Loading this row&rsquo;s history…</span>;
  if (state === "error" || !data) {
    return (
      <span>
        Couldn&rsquo;t load this row&rsquo;s history.{" "}
        <button
          type="button"
          onClick={onRetry}
          className="rounded-sm underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          Try again
        </button>
      </span>
    );
  }
  if (data.first_delivered_at === null || data.last_delivered_at === null) {
    return <span>{awaitingList ? "No list yet. Run now makes the first one." : "Not built yet."}</span>;
  }
  if (!counted) {
    return (
      <span>
        Built <b className="font-semibold text-foreground">{builtAt(data.last_delivered_at)}</b>.
      </span>
    );
  }
  // The rate is only shown for picks old enough to judge: a row delivered last night lands 0% for no
  // reason but time, and reading that as failure sends someone to change settings that were fine.
  return (
    <span>
      Built <b className="font-semibold text-foreground">{builtAt(data.last_delivered_at)}</b>,{" "}
      {data.matured === null ? (
        <>
          <b className="font-semibold text-foreground tabular-nums">{data.watched.toLocaleString()}</b> watched so far,
          too early to judge (picks count after {data.matured_days} days).
        </>
      ) : (
        <>
          <b className="font-semibold text-foreground tabular-nums">
            {data.matured.rate === null ? "—" : `${Math.round(data.matured.rate * 100)}%`}
          </b>{" "}
          of judged picks watched.
        </>
      )}
    </span>
  );
}

/**
 * The row editor's controls that change Plex the moment they are pressed, kept in the title area and
 * apart from the draft below that only Save sends: the on/off switch, Rename on Plex, and Run now.
 *
 * The artwork is NOT here: its source and text are part of the draft and save with Save changes, and
 * only the image upload inside it writes at once.
 */
export function RowLiveActions({
  collection,
  enableDisabled,
  onEnableSaving,
  onEnableSaved,
  renameDisabled,
  onRename,
}: {
  /** The row as saved, with the switch's own change folded in. */
  collection: Collection;
  enableDisabled: boolean;
  onEnableSaving: (saving: boolean) => void;
  onEnableSaved: (enabled: boolean) => void;
  renameDisabled: boolean;
  onRename: () => void;
}) {
  return (
    <div role="group" aria-label="Row actions" className="flex flex-wrap items-center gap-2">
      <div data-setting="enabled" className="contents">
        <RowEnableToggle
          collection={collection}
          showState
          disabled={enableDisabled}
          onSaving={onEnableSaving}
          onSaved={onEnableSaved}
        />
      </div>
      <Button variant="outline" size="sm" disabled={renameDisabled} onClick={onRename}>
        <TextCursorInput aria-hidden="true" />
        Rename on Plex…
      </Button>
      <RowRunAction collection={collection} variant="outline" />
    </div>
  );
}

/** Under the title: whether the row is off, its record, and what Run now would leave out. */
export function RowStatus({
  collection,
  unsaved,
  history,
  historyState,
  onRetryHistory,
}: {
  collection: Collection;
  /** The form differs from the saved row, which is what Run now builds. */
  unsaved: boolean;
  history: RowEffectiveness | undefined;
  historyState: "loading" | "error" | "ready";
  onRetryHistory: () => void;
}) {
  return (
    <div className="space-y-2 text-sm text-muted-foreground">
      {!collection.enabled && (
        // Saving `enabled: false` removes its collections there and then (`rows/changes.py`, RECONCILE
        // collection.disable), and runs skip a row that is off.
        <p className="text-foreground">Off, not on Plex. Nothing builds until you turn it on.</p>
      )}
      <p>
        <HistoryLine
          data={history}
          state={historyState}
          onRetry={onRetryHistory}
          counted={!collection.trailer_row}
          awaitingList={collection.theme_mode === "agent" && !collection.theme_name && collection.enabled}
        />{" "}
        <Link
          to={`/runs?row=${encodeURIComponent(collection.slug)}`}
          className="rounded-sm underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          See runs
        </Link>
      </p>
      {/* Run builds the row AS SAVED, which is a trap next to a form you have been editing —
          nothing about the button says the changes on screen won't be in it. */}
      {unsaved && (
        <p className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-foreground">
          Run now uses the saved row. Press <strong>Save changes</strong> first to include your edits.
        </p>
      )}
    </div>
  );
}
