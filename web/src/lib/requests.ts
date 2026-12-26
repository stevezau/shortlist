import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import type { ArrStatus, RequestCandidate, Settings } from "@/lib/types";

/** Where a request is filed, and which of Radarr, Sonarr and Overseerr are set up enough to use. */
type RequestReadiness = {
  target: "arr" | "overseerr";
  radarrReady: boolean;
  sonarrReady: boolean;
  overseerrReady: boolean;
};

/**
 * Derives request readiness from the saved settings, for the row editor and Settings → Requests to
 * decide which controls can do anything.
 *
 * "Ready" is a URL on file and a key that's actually SAVED (redacted, not a value someone is
 * mid-typing). The server needs both to reach the app.
 */
export function requestReadiness(settings: Settings | undefined): RequestReadiness {
  const s = settings ?? {};
  const ready = (app: "radarr" | "sonarr" | "overseerr") =>
    Boolean(settingString(s, `requests.${app}.url`)) &&
    settingString(s, `requests.${app}.apikey`) === REDACTED;
  return {
    target:
      settingString(s, "requests.target", "arr") === "overseerr"
        ? "overseerr"
        : "arr",
    radarrReady: ready("radarr"),
    sonarrReady: ready("sonarr"),
    overseerrReady: ready("overseerr"),
  };
}

/** A stored number, or null when none is set: never a silent 0, which would be a bar nobody chose. */
export function readOptionalNumber(raw: unknown): number | null {
  if (raw === null || raw === undefined || raw === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

/** The stored preferred languages, cleaned: the screens must render whatever is already in the
 *  database rather than assume they wrote it. */
export function readLanguages(raw: unknown): string[] {
  if (!Array.isArray(raw)) return ["en"];
  return raw
    .filter((c): c is string => typeof c === "string")
    .map((c) => c.trim().toLowerCase())
    .filter((c, i, all) => c.length === 2 && all.indexOf(c) === i);
}

/**
 * Which of the four things the Arr column can be saying about one title.
 *
 * Three of these would render as the SAME nothing if the badge only knew a status string: a
 * lookup still in flight, an Arr that never answered, and a title genuinely absent from both apps
 * are indistinguishable on screen, and without polling, "in flight" and "never answered" are both
 * states you could sit in indefinitely with no way to tell.
 */
export type ArrView =
  | { kind: "checking" }
  | { kind: "unreachable"; app: string }
  | { kind: "status"; status: string }
  | { kind: "none" };

/**
 * What one title's Arr column should say, from the live query and that title's kind.
 *
 * Keyed on media type because the apps fail independently: a dead Sonarr must not put "can't reach
 * Radarr" on a film, which is the same one-app-must-not-blank-the-other rule the endpoint follows.
 */
export function arrViewFor(
  item: RequestCandidate,
  status: ArrStatus | undefined,
  isPending: boolean,
): ArrView {
  const isMovie = item.media_type === "movie";
  if (isPending) return { kind: "checking" };
  if (!status) return { kind: "none" }; // the fetch failed outright; the page says so elsewhere
  // Overseerr answers for films and shows alike, so when it is the route there is no per-media-type
  // app to name — and the two Arr fields are always "off", which must not read as "reachable".
  const viaSeerr = status.overseerr !== "off";
  const reach = viaSeerr
    ? status.overseerr
    : isMovie
      ? status.radarr
      : status.sonarr;
  if (reach === "unreachable") {
    const app = viaSeerr ? "Overseerr" : isMovie ? "Radarr" : "Sonarr";
    return { kind: "unreachable", app };
  }
  const found = status.statuses[String(item.id)];
  return found ? { kind: "status", status: found } : { kind: "none" };
}
