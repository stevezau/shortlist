import type { ConnectionTestResult } from "@/lib/types";

/** Exception classes whose message our own server code writes as a sentence for the owner. */
const OUR_ERRORS = new Set(["ArrError", "SeerrError", "MdbListError", "TraktError", "TmdbError", "RuntimeError"]);

/** Messages of those classes that only report what broke: "Radarr unreachable (ConnectError)", or
 *  "TMDB API error HTTP 401 for /configuration". */
const TECHNICAL = /unreachable \(|API error HTTP/;

/**
 * A failed connection test in plain English.
 *
 * The server sends either a finished explanation (Plex that did not answer) or `Type: message`
 * ("ConnectError: All connection attempts failed"). Sentences written for the owner are shown as they are:
 * they often carry the fix. For the rest, the three failures people actually hit — nothing answering at the
 * address, a refused key, a slow answer — get a sentence with the next step, and anything else is left as
 * the server wrote it, because guessing at an unfamiliar error is worse than showing it.
 */
export function plainTestMessage(result: ConnectionTestResult, service: string, address?: string): string {
  const raw = result.message;
  if (result.ok) return raw;
  const [, type, text = ""] = raw.match(/^([A-Z]\w*): ([\s\S]*)$/) ?? [];
  if (!type) return raw;
  if (OUR_ERRORS.has(type) && !TECHNICAL.test(text)) return text;
  const at = address ? ` at ${address}` : "";
  if (/\b(401|403)\b|unauthori[sz]ed|forbidden|invalid api key|invalid token/i.test(raw))
    return `${service} refused the key${at}. Check it and press Test.`;
  if (/timeout|timed out/i.test(raw)) return `${service} did not answer in time${at}. Check the address and press Test.`;
  if (/connect|connection|refused|resolve|name or service|no route|unreachable/i.test(raw))
    return `Couldn’t reach ${service}${at}. Check the address and press Test.`;
  return raw;
}
