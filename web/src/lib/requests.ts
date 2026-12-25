import { REDACTED } from "@/lib/constants";
import { settingString } from "@/lib/format";
import type { Settings } from "@/lib/types";

/** Where a request is filed, and which of Radarr, Sonarr and Overseerr are set up enough to use. */
type RequestReadiness = {
  target: "arr" | "overseerr";
  radarrReady: boolean;
  sonarrReady: boolean;
  overseerrReady: boolean;
};

/**
 * Derives request readiness from the saved settings, for the row editor and Settings › Requests to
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
