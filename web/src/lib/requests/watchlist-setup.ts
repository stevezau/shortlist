import type { Settings } from "@/lib/types";

/** What to switch on before Watchlist titles do anything. Names only the missing one when the settings say so. */
export function watchlistSetupPrompt(settings: Settings | undefined): string {
  const findOn = settings?.["requests.enabled"] === true;
  const sendOn = String(settings?.["requests.watchlist_mode"] ?? "off") !== "off";
  if (findOn && !sendOn) return "Turn on Send Watchlist titles first";
  if (sendOn && !findOn) return "Turn on Find missing titles first";
  return "Turn on Find missing titles and Send Watchlist titles first";
}
