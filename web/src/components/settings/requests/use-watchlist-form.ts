import { useSettingsForm } from "@/lib/autosave";
import { settingNumber } from "@/lib/format";
import { asWatchlistMode } from "@/lib/requests/watchlist-modes";
import type { Settings } from "@/lib/types";

const readForm = (settings: Settings) => ({
  mode: asWatchlistMode(settings["requests.watchlist_mode"]),
  weekly: settingNumber(settings, "requests.watchlist_weekly", 5),
});

/** The autosave form of the Watchlist settings. Held above the pages, so a failed save shows on whichever one is open. */
export function useWatchlistForm(settings: Settings) {
  const { form, set, ...save } = useSettingsForm(readForm(settings), (next) => ({
    "requests.watchlist_mode": next.mode,
    "requests.watchlist_weekly": next.weekly,
  }));
  return { form, set, save };
}

export type WatchlistFormState = ReturnType<typeof useWatchlistForm>;
