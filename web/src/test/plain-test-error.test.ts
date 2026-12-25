import { describe, expect, it } from "vitest";

import { plainTestMessage } from "@/lib/plain-test-error";

const fail = (message: string) => ({ ok: false, message });

describe("plainTestMessage", () => {
  it("says nothing answered at the address, and what to do", () => {
    expect(plainTestMessage(fail("ConnectError: All connection attempts failed"), "Radarr", "http://radarr:7878")).toBe(
      "Couldn’t reach Radarr at http://radarr:7878. Check the address and press Test.",
    );
  });

  it("says a refused key, and a slow answer", () => {
    expect(plainTestMessage(fail("HTTPStatusError: 401 Unauthorized"), "Sonarr")).toBe(
      "Sonarr refused the key. Check it and press Test.",
    );
    expect(plainTestMessage(fail("ReadTimeout: timed out"), "Plex")).toBe(
      "Plex did not answer in time. Check the address and press Test.",
    );
  });

  it("leaves a success and an unfamiliar failure exactly as the server wrote them", () => {
    expect(plainTestMessage({ ok: true, message: "TMDB key works" }, "TMDB")).toBe("TMDB key works");
    expect(plainTestMessage(fail("ValueError: weird"), "TMDB")).toBe("ValueError: weird");
  });

  it.each([
    "ArrError: Radarr rejected the API key",
    "SeerrError: Overseerr accepted the API key but refused this. Its account needs the Manage Requests permission.",
    "MdbListError: MDBList rejected the API key",
    "TraktError: Trakt refused the request (HTTP 403). API keys now need a Trakt VIP subscription.",
    "RuntimeError: TMDB rejected the key",
    "TmdbError: TMDB rejected the API key",
    "RuntimeError: SearXNG refused the JSON format (403). Add json to search.formats and restart it.",
  ])("shows a sentence our server wrote without its class name: %s", (raw) => {
    expect(plainTestMessage(fail(raw), "Service")).toBe(raw.slice(raw.indexOf(": ") + 2));
  });

  it("still translates our clients' bare reports of what broke", () => {
    expect(plainTestMessage(fail("ArrError: Radarr unreachable (ConnectError)"), "Radarr")).toBe(
      "Couldn’t reach Radarr. Check the address and press Test.",
    );
    expect(plainTestMessage(fail("SeerrError: Overseerr unreachable (ReadTimeout)"), "Overseerr")).toBe(
      "Overseerr did not answer in time. Check the address and press Test.",
    );
    expect(plainTestMessage(fail("RuntimeError: TMDB API error HTTP 401 for /configuration"), "TMDB")).toBe(
      "TMDB refused the key. Check it and press Test.",
    );
  });

  it("shows the server's own Plex explanation as written", () => {
    const advice =
      "Shortlist could not reach Plex at https://203-0-113-7.abc.plex.direct:32400: the connection was refused, so " +
      "nothing is answering at that address. This is your server's internet address. Use an address on your own " +
      "network instead.";
    expect(plainTestMessage(fail(advice), "Plex", "http://plex:32400")).toBe(advice);
  });
});
