import { describe, expect, it } from "vitest";

import { REDACTED } from "@/lib/constants";
import { readLanguages, requestReadiness } from "@/lib/requests/requests";
import type { Settings } from "@/lib/types";

function settings(overrides: Record<string, unknown>): Settings {
  return overrides as unknown as Settings;
}

describe("requestReadiness", () => {
  it("defaults to arr with nothing set up when settings haven't loaded", () => {
    expect(requestReadiness(undefined)).toEqual({
      target: "arr",
      radarrReady: false,
      sonarrReady: false,
      overseerrReady: false,
    });
  });

  it("reads overseerr as the target only when it's exactly that value", () => {
    expect(requestReadiness(settings({ "requests.target": "overseerr" })).target).toBe(
      "overseerr",
    );
    expect(requestReadiness(settings({ "requests.target": "arr" })).target).toBe("arr");
  });

  it("is not ready with a URL but no saved key", () => {
    expect(
      requestReadiness(
        settings({
          "requests.radarr.url": "http://radarr.local",
          "requests.radarr.apikey": "just-typed-not-saved",
        }),
      ).radarrReady,
    ).toBe(false);
  });

  it("is not ready with a saved key but no URL", () => {
    expect(
      requestReadiness(settings({ "requests.sonarr.apikey": REDACTED })).sonarrReady,
    ).toBe(false);
  });

  it("is ready with both a URL and a saved (redacted) key", () => {
    const readiness = requestReadiness(
      settings({
        "requests.radarr.url": "http://radarr.local",
        "requests.radarr.apikey": REDACTED,
        "requests.sonarr.url": "http://sonarr.local",
        "requests.sonarr.apikey": REDACTED,
      }),
    );
    expect(readiness.radarrReady).toBe(true);
    expect(readiness.sonarrReady).toBe(true);
  });

  it("holds Overseerr to the same rule", () => {
    const url = { "requests.overseerr.url": "http://seerr.local" };
    expect(requestReadiness(settings(url)).overseerrReady).toBe(false);
    expect(
      requestReadiness(settings({ ...url, "requests.overseerr.apikey": REDACTED })).overseerrReady,
    ).toBe(true);
  });
});

describe("readLanguages", () => {
  it("keeps each two-letter code once, lower-cased", () => {
    expect(readLanguages(["EN", " fr ", "en", "eng", 4])).toEqual(["en", "fr"]);
    expect(readLanguages(undefined)).toEqual(["en"]);
  });
});
