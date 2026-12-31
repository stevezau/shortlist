import { NumberInput } from "@/components/fields/number-input";
import { ANCHOR } from "@/components/settings/requests/shared";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistFeedStatus } from "@/components/settings/watchlist-feed-status";
import { Label } from "@/components/ui/label";
import { WATCHLIST_MODES } from "@/lib/requests/watchlist-modes";
import { cn } from "@/lib/utils";

/** The server's ceiling (`MAX_WATCHLIST_WEEKLY`). */
const MAX_WEEKLY = 50;

/** The third question on Basics: what adding a title to a Plex Watchlist does. The email and the trailer row both
 *  rely on it. */
export function WatchlistSection({ watchlist }: { watchlist: WatchlistFormState }) {
  const { form, set } = watchlist;
  return (
    <div id="watchlist-requests" className={cn("space-y-4 p-4 sm:px-5", ANCHOR)}>
      <fieldset className="space-y-2">
        <legend className="mb-1 text-sm font-medium">When someone adds a title to their Plex Watchlist</legend>
        <p className="!mt-0 text-sm text-muted-foreground">For titles your server doesn’t have.</p>
        {WATCHLIST_MODES.map((mode) => (
          <label
            key={mode.value}
            className="flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5 text-sm has-[:checked]:border-primary"
          >
            <input
              type="radio"
              name="watchlist-mode"
              checked={form.mode === mode.value}
              onChange={() => set({ mode: mode.value })}
              aria-describedby={mode.hint ? `watchlist-${mode.value}-hint` : undefined}
              aria-label={mode.label}
              className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
            />
            <span>
              <span className="block font-medium">{mode.label}</span>
              {mode.hint && (
                <span id={`watchlist-${mode.value}-hint`} className="block text-muted-foreground">
                  {mode.hint}
                </span>
              )}
            </span>
          </label>
        ))}
      </fieldset>
      {(form.mode === "send_all" || form.mode === "send_suggested") && (
        <div className="space-y-2">
          <Label htmlFor="watchlist-weekly" className="block">
            Most titles requested for one person per week
          </Label>
          <NumberInput
            id="watchlist-weekly"
            min={1}
            max={MAX_WEEKLY}
            value={form.weekly}
            onCommit={(weekly) => set({ weekly })}
            className="w-24"
          />
        </div>
      )}
      {form.mode !== "off" && (
        <p className="max-w-prose text-sm text-muted-foreground">
          Titles already on a Watchlist when you change this wait for you, and titles you deleted before are left out.
        </p>
      )}
      {form.mode !== "off" && <WatchlistFeedStatus />}
    </div>
  );
}
