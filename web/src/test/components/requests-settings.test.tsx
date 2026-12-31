import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { SettingsTabs } from "@/components/settings/section-layout";
import { BasicsPage } from "@/components/settings/requests/basics-page";
import { DownloadsPage } from "@/components/settings/requests/downloads-page";
import { RequestsTab } from "@/components/settings/requests/requests-tab";
import { TitlesPage } from "@/components/settings/requests/titles-page";
import { useRequestsForm } from "@/components/settings/requests/use-requests-form";
import { useWatchlistForm } from "@/components/settings/requests/use-watchlist-form";
import type { Settings } from "@/lib/types";

const { putSettings, getSeerrOptions, getArrOptions } = vi.hoisted(() => ({
  getArrOptions: vi.fn(),
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
  getSeerrOptions: vi.fn(() =>
    Promise.resolve({
      // An admin that approves instantly and a service account that does not — the two ends of the
      // choice this screen exists to make legible.
      users: [
        {
          id: 1,
          name: "serverowner",
          auto_approve_movies: true,
          auto_approve_tv: true,
          is_plex_user: true,
        },
        {
          id: 4,
          name: "Shortlist",
          auto_approve_movies: false,
          auto_approve_tv: false,
          is_plex_user: false,
        },
        {
          id: 7,
          name: "Guest",
          auto_approve_movies: true,
          auto_approve_tv: false,
          is_plex_user: true,
        },
      ],
      default_user_id: 1,
    }),
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    putSettings: (values: Settings) => putSettings(values),
    testConnection: () => Promise.resolve({ ok: true, message: "Connected" }),
    getArrOptions: () => getArrOptions(),
    getSeerrOptions: () => getSeerrOptions(),
    previewHolds: () => Promise.resolve({ checked: 0, waiting: 0, held: [], unread: 0 }),
    getTmdbTags: () => Promise.resolve([]),
    getTmdbCompanies: () => Promise.resolve([]),
    getTrailerStatus: () => Promise.resolve({ on: false }),
  },
}));

// The tab's other two pages have their own tests.
vi.mock("@/components/settings/email-section", () => ({ EmailSection: () => null }));
vi.mock("@/components/settings/trailers-section", () => ({ TrailersSection: () => null }));

/** Requests on, judging by IMDb, with an MDBList key already saved (the key lives in Connections now). */
const WITH_SAVED_MDBLIST_KEY: Settings = {
  "requests.enabled": true,
  "requests.rating_source": "imdb",
  "requests.mdblist.apikey": "•••••", // a saved secret always reads back redacted
};

/** The three pages the one autosave form is spread over, all on screen at once. */
function FormPages({ settings }: { settings: Settings }) {
  const requests = useRequestsForm(settings);
  const watchlist = useWatchlistForm(settings);
  return (
    <>
      <BasicsPage settings={settings} requests={requests} watchlist={watchlist} />
      <TitlesPage requests={requests} />
      <DownloadsPage requests={requests} />
    </>
  );
}

function renderPanel(settings: Settings = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter><FormPages settings={settings} /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RequestsSettings", () => {
  beforeEach(() => {
    putSettings.mockClear();
    // Reset per test: one describe below points this at a rejection, and a leaked failure would
    // make every later account-list assertion pass for the wrong reason.
    getArrOptions.mockReset();
    getArrOptions.mockResolvedValue({ quality_profiles: [], root_folders: [] });
    getSeerrOptions.mockReset();
  });

  it("keeps the config hidden until requests are turned on", async () => {
    renderPanel();
    // The explainer is always shown; the app config only appears once enabled.
    expect(screen.getByText("Find missing titles")).toBeTruthy();
    expect(screen.queryByText("Radarr")).toBeNull();

    await userEvent.click(
      screen.getByLabelText("Find missing titles"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Switch on requests" }));

    // Neither app is connected, so their cards stay away and the box above says what to do.
    expect(screen.getByText("Connect Radarr or Sonarr to start requesting")).toBeTruthy();
    expect(screen.queryByText("Radarr")).toBeNull();
    // The legend, exactly — the auto-send copy now says "guardrails" too, so a loose regex
    // matches three nodes.
    expect(screen.getByText("Rules for every request")).toBeTruthy();
  });

  it("points to Connections when neither app is connected", async () => {
    renderPanel();
    await userEvent.click(
      screen.getByLabelText("Find missing titles"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Switch on requests" }));
    // The connection (address + key) lives in Connections now; blank settings show the prompt
    // and a way to get there rather than profile/folder dropdowns.
    expect(
      screen.getByText(/Connect Radarr or Sonarr to start requesting/i),
    ).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /Go to Connections/i })).toHaveLength(1);
  });

  it("auto-saves the enabled flag and thresholds (no Save button)", async () => {
    renderPanel({
      "requests.min_rating": 7,
      "requests.min_votes": 100,
      "requests.max_per_run": 5,
    });
    await userEvent.click(
      screen.getByLabelText("Find missing titles"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Switch on requests" }));
    // No Save button — flipping the toggle persists on its own (debounced).
    expect(screen.queryByRole("button", { name: /Save requests/i })).toBeNull();
    await waitFor(() => expect(putSettings).toHaveBeenCalled());

    const payload = putSettings.mock.calls.at(-1)?.[0] ?? {};
    // Only what was touched. Re-sending the rest would undo a change made elsewhere since the page
    // opened, and the connection's URL and key belong to Connections.
    expect(payload).toEqual({ "requests.enabled": true, "requests.auto_send": false });
  });

  it("saves held genres and tags, and loads the ones already saved", async () => {
    renderPanel({
      "requests.enabled": true,
      "requests.hold_genres": [99],
      "requests.hold_tags": { "9716": "stand-up comedy" },
    });
    const movies = within(await screen.findByRole("group", { name: "Movies" }));
    expect(movies.getByRole("button", { name: "Documentary" })).toHaveAttribute("aria-pressed", "true");
    expect(movies.getByRole("button", { name: /Remove tag stand-up comedy/i })).toBeInTheDocument();

    await userEvent.click(movies.getByRole("button", { name: "Music" }));
    await userEvent.click(movies.getByRole("button", { name: "Add tag concert film" }));
    await waitFor(() =>
      expect(putSettings.mock.calls.at(-1)?.[0]).toMatchObject({
        "requests.hold_genres": [99, 10402],
        "requests.hold_tags": { "9716": "stand-up comedy", "156205": "concert film" },
      }),
    );
  });

  it("saves the Shows panel to its own keys, leaving the movie picks alone", async () => {
    renderPanel({
      "requests.enabled": true,
      "requests.hold_genres": [99],
      "requests.hold_show_except_min_rating": 8.5,
    });
    const shows = within(await screen.findByRole("group", { name: "Shows" }));
    // The saved movie genre is a movie pick: the Shows panel's Documentary is its own button.
    expect(shows.getByRole("button", { name: "Documentary" })).toHaveAttribute("aria-pressed", "false");
    expect(shows.getByRole("button", { name: /Send anyway if/ })).toHaveTextContent("1 exception");

    await userEvent.click(shows.getByRole("button", { name: "Reality" }));
    await userEvent.click(shows.getByRole("button", { name: "Add tag anime" }));
    await waitFor(() =>
      expect(putSettings.mock.calls.at(-1)?.[0]).toMatchObject({
        "requests.hold_show_genres": [10764],
        "requests.hold_show_tags": { "210024": "anime" },
      }),
    );
    for (const [payload] of putSettings.mock.calls) {
      expect(Object.keys(payload).filter((key) => !key.startsWith("requests.hold_show_"))).toEqual([]);
    }
  });

  it("hides the hold picks while auto-send is off, when every title waits anyway", async () => {
    renderPanel({ "requests.enabled": true, "requests.auto_send": false });
    await screen.findByText("When Shortlist finds a title");
    expect(screen.queryByText("Always ask me about these")).toBeNull();
  });

  it("saves the tag-by-person switch, off unless the owner turns it on", async () => {
    renderPanel({ "requests.enabled": true });
    const toggle = await screen.findByLabelText(
      /Also tag requests with the name of the person/i,
    );
    expect(toggle).not.toBeChecked();

    await userEvent.click(toggle);
    await waitFor(() =>
      expect(putSettings.mock.calls.at(-1)?.[0]).toMatchObject({
        "requests.auto_user_tag": true,
      }),
    );
  });

  it("shows the saved card language and saves a new one", async () => {
    renderPanel({ "requests.enabled": true, "requests.display_language": "de-DE" });
    const select = await screen.findByLabelText("Show titles in");
    expect(select).toHaveValue("de-DE");

    await userEvent.selectOptions(select, "fr-CA");

    await waitFor(() =>
      expect(putSettings.mock.calls.at(-1)?.[0]).toMatchObject({
        "requests.display_language": "fr-CA",
      }),
    );
  });

  it("still shows a saved card language the list does not offer", async () => {
    renderPanel({ "requests.enabled": true, "requests.display_language": "de-AT" });

    expect(await screen.findByLabelText("Show titles in")).toHaveValue("de-AT");
  });

  it("saves an upper year bound and warns when the range can match nothing", async () => {
    renderPanel({ "requests.enabled": true });

    const before = await screen.findByLabelText(/Released on or before/i);
    await userEvent.clear(before);
    await userEvent.type(before, "1990{Enter}");
    await waitFor(() =>
      expect(putSettings.mock.calls.at(-1)?.[0]).toHaveProperty(
        "requests.max_year",
        1990,
      ),
    );

    // An upper bound earlier than the lower bound can match nothing — the form says so.
    const after = screen.getByLabelText(/Released on or after/i);
    await userEvent.type(after, "2010{Enter}");
    expect(
      await screen.findByText(/no titles can match/i),
    ).toBeTruthy();
  });

  it("warns and points to Connections when a non-TMDB source has no MDBList key", async () => {
    // rating_source=imdb but no key on file: the key now lives in Connections, so the panel must
    // warn that the choice won't take effect and route the owner there — never save a key itself.
    renderPanel({ "requests.enabled": true, "requests.rating_source": "imdb" });

    expect(await screen.findByText(/MDBList isn.t connected/i)).toBeTruthy();
    expect(
      screen.getByRole("button", { name: /Set up MDBList in Connections/i }),
    ).toBeTruthy();
    // The key field is gone from Requests entirely — no way to type a secret here anymore.
    expect(screen.queryByLabelText(/MDBList API key/i)).toBeNull();
    for (const [payload] of putSettings.mock.calls) {
      expect(payload).not.toHaveProperty("requests.mdblist.apikey");
    }
  });

  it("shows the MDBList connection is in use when its key is saved", async () => {
    renderPanel(WITH_SAVED_MDBLIST_KEY);
    // Connected: a plain confirmation pointing to Connections, and no warning.
    expect(
      await screen.findByText(/Uses the MDBList key/i),
    ).toBeTruthy();
    expect(screen.queryByText(/MDBList isn.t connected/i)).toBeNull();
  });

  it("shows no MDBList messaging at all when judging by TMDB", async () => {
    // TMDB needs no external ratings service, so neither the connected note nor the warning belongs
    // here — a regression dropping the `!== "tmdb"` guard would wrongly show one of them.
    renderPanel({ "requests.enabled": true, "requests.rating_source": "tmdb" });
    expect(await screen.findByText("Rules for every request")).toBeTruthy();
    expect(screen.queryByText(/Uses the MDBList key/i)).toBeNull();
    expect(screen.queryByText(/MDBList isn.t connected/i)).toBeNull();
  });

  it("hides the connect prompt and shows the filing pickers once an app is connected", async () => {
    renderPanel({
      "requests.radarr.url": "http://radarr",
      "requests.radarr.apikey": "•••••", // a saved key comes back redacted -> "connected"
    });
    await userEvent.click(
      screen.getByLabelText("Find missing titles"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Switch on requests" }));
    // Radarr is connected, so the top "connect first" callout is gone and its filing pickers render.
    expect(
      screen.queryByText(/Connect Radarr or Sonarr to start requesting/i),
    ).toBeNull();
    expect(await screen.findByText("Quality")).toBeTruthy();
    expect(screen.getByText("Save to")).toBeTruthy();
  });

  describe("a saved quality profile or folder that Radarr does not list", () => {
    const RADARR: Settings = {
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr",
      "requests.radarr.apikey": "•••••",
      "requests.radarr.quality_profile_id": 9,
      "requests.radarr.root_folder": "/data/Gone",
    };

    it("shows the saved choice as gone, not the first one in the list", async () => {
      getArrOptions.mockResolvedValue({
        quality_profiles: [{ id: 1, name: "HD-1080p" }],
        root_folders: [{ id: 1, path: "/data/Movies" }],
      });
      renderPanel(RADARR);

      await screen.findByRole("option", { name: "HD-1080p" });
      expect(screen.getByLabelText("Quality")).toHaveDisplayValue("Profile #9 (no longer available)");
      expect(screen.getByLabelText("Save to")).toHaveDisplayValue("/data/Gone (no longer available)");

      // Picking the first real profile is a change now, so it saves.
      await userEvent.selectOptions(screen.getByLabelText("Quality"), "1");
      await waitFor(() =>
        expect(putSettings).toHaveBeenLastCalledWith({ "requests.radarr.quality_profile_id": 1 }),
      );
    });

    it("keeps the saved choice on screen when Radarr cannot be reached", async () => {
      getArrOptions.mockRejectedValue(new Error("down"));
      renderPanel(RADARR);

      expect(await screen.findByText(/Couldn.t reach Radarr/)).toBeInTheDocument();
      expect(screen.getByLabelText("Quality")).toHaveDisplayValue("Profile #9");
      expect(screen.getByLabelText("Save to")).toHaveDisplayValue("/data/Gone");
    });
  });

  describe("number boxes", () => {
    const ON: Settings = { "requests.enabled": true, "requests.min_rating": 7, "requests.min_demand": 4 };

    it("lets a box be cleared and retyped, saving only the finished number", async () => {
      renderPanel(ON);
      const wanted = await screen.findByLabelText("Wanted by at least");

      await userEvent.clear(wanted);
      await userEvent.type(wanted, "3");
      expect(wanted).toHaveValue(3);
      await userEvent.tab();

      await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "requests.min_demand": 3 }));
      expect(putSettings).toHaveBeenCalledTimes(1);
    });

    it("keeps the saved rating when the box is left empty, rather than saving no limit", async () => {
      renderPanel(ON);
      const rating = await screen.findByLabelText("Minimum TMDB rating");

      await userEvent.clear(rating);
      await userEvent.tab();

      expect(rating).toHaveValue(7);
    });

    it("holds an impossible rating to 10, so the save is not refused", async () => {
      renderPanel(ON);
      const rating = await screen.findByLabelText("Minimum TMDB rating");

      await userEvent.clear(rating);
      await userEvent.type(rating, "75{Enter}");

      await waitFor(() => expect(putSettings).toHaveBeenLastCalledWith({ "requests.min_rating": 10 }));
    });

    it("saves the rest of the panel while a rating exception is not above 0", async () => {
      renderPanel({ ...ON, "requests.hold_genres": [99] });
      const movies = within(await screen.findByRole("group", { name: "Movies" }));
      await userEvent.click(movies.getByRole("button", { name: /Send anyway if/ }));

      await userEvent.type(movies.getByLabelText("Rated at least"), "0");
      await userEvent.click(movies.getByRole("button", { name: "Music" }));

      await waitFor(() => expect(putSettings).toHaveBeenLastCalledWith({ "requests.hold_genres": [99, 10402] }));
      expect(movies.getByText("Enter a rating above 0, or clear the box.")).toBeInTheDocument();
    });
  });

  it("offers the amount-of-a-show choice for Sonarr and saves it", async () => {
    // Issue #100: every show used to arrive with all seasons monitored, so a twelve-season show
    // started twelve seasons of downloads the night it was picked.
    renderPanel({
      "requests.enabled": true,
      "requests.sonarr.url": "http://sonarr",
      "requests.sonarr.apikey": "•••••",
    });

    // The control became a start + count + "Every season" tick (#154), so the old select is gone.
    const every = await screen.findByRole("checkbox", { name: "Every season" });
    expect(every).toBeChecked();
    await userEvent.click(every);

    expect(screen.getByText(/Season 1 only/)).toBeTruthy();
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith(
        expect.objectContaining({ "requests.sonarr.monitor": "firstSeason" }),
      ),
    );
  });

  it("offers the same choice, without Sonarr-only modes, when Overseerr is the route", async () => {
    renderPanel({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr",
      "requests.overseerr.apikey": "•••••",
      "requests.sonarr.monitor": "lastSeason",
      "requests.season_count": 2,
    });

    expect(
      await screen.findByRole("button", { name: "Last seasons" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "Pilot episode" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "More seasons" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith(
        expect.objectContaining({ "requests.season_count": 3 }),
      ),
    );
  });

  it("does not offer it for Radarr, which has no seasons to limit", async () => {
    renderPanel({
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr",
      "requests.radarr.apikey": "•••••",
    });
    await screen.findByText("Quality");
    expect(screen.queryByRole("checkbox", { name: "Every season" })).toBeNull();
  });

  it("teaches the auto-send choice before the guardrails it sits on top of", async () => {
    renderPanel({ "requests.enabled": true });
    const autoSend = await screen.findByText("When Shortlist finds a title");
    const guardrails = screen.getByText("Rules for every request");
    // DOCUMENT_POSITION_FOLLOWING (4): guardrails come AFTER the auto-send fieldset. Read the other
    // way round, "Minimum rating 7" looked like the bar for requesting at all.
    expect(
      autoSend.compareDocumentPosition(guardrails) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it.each([20, 0])("shows a per-run cap of %d, which is none of the chips", async (cap) => {
    renderPanel({ "requests.enabled": true, "requests.max_per_run": cap });

    expect(await screen.findByLabelText("Most in one run (custom value)")).toHaveValue(cap);
  });

  it("saves a typed per-run cap once, when it is finished", async () => {
    renderPanel({ "requests.enabled": true, "requests.max_per_run": 5 });
    const caps = await screen.findByRole("group", { name: "Most in one run" });

    await userEvent.click(within(caps).getByRole("button", { name: "Custom…" }));
    const box = within(caps).getByLabelText("Most in one run (custom value)");
    await userEvent.clear(box);
    await userEvent.type(box, "20{Enter}");

    await waitFor(() => expect(putSettings).toHaveBeenLastCalledWith({ "requests.max_per_run": 20 }));
    expect(putSettings).not.toHaveBeenCalledWith({ "requests.max_per_run": 2 });
  });

  it("keeps the per-run cap with automatic sending, since that is all it caps", async () => {
    // `max_per_run` is only ever checked after the auto-send bars (`request_missing`), so with
    // automatic sending off it can never be reached — and must not read as a limit on the inbox.
    renderPanel({ "requests.enabled": true, "requests.auto_send": false });
    expect(await screen.findByText("Rules for every request")).toBeTruthy();
    expect(
      screen.queryByText("Most in one run"),
    ).toBeNull();

    await userEvent.click(
      screen.getByRole("radio", { name: /Request the strongest ones/ }),
    );
    expect(
      screen.getByText("Most in one run"),
    ).toBeTruthy();
  });

  describe("language", () => {
    const ON = { "requests.enabled": true };

    it("ships on 'Any language', so an upgrade changes nobody's requests", async () => {
      renderPanel(ON);
      await screen.findByText("Rules for every request");
      expect(
        screen.getByRole("button", { name: "Any language", pressed: true }),
      ).toBeTruthy();
    });

    it("hides the language list and the second bar while the mode is 'Any'", async () => {
      // On "any" neither is read at all, and a number on screen that nothing applies is worse than
      // no number: it reads as a bar that is in force.
      renderPanel(ON);
      await screen.findByText("Rules for every request");
      expect(screen.queryByLabelText("Add a language")).toBeNull();
      expect(
        screen.queryByLabelText(/Minimum TMDB rating, other languages/i),
      ).toBeNull();
    });

    it("shows the derived bar rather than an empty box when nothing is set", async () => {
      // min_rating 7 + 1.5 = 8.5. The field must show the number the run will use — the setting's
      // whole point is that it follows the owner's own floor rather than a constant of ours.
      renderPanel({ ...ON, "requests.language_mode": "prefer" });
      const bar = await screen.findByLabelText(
        /Minimum TMDB rating, other languages/i,
      );
      expect((bar as HTMLInputElement).value).toBe("8.5");
      expect(
        screen.getByText(/Minimum rating plus 1.5/i),
      ).toBeTruthy();
    });

    it("moves the derived bar when the owner's own floor moves", async () => {
      renderPanel({
        ...ON,
        "requests.language_mode": "prefer",
        "requests.min_rating": 6,
      });
      const bar = await screen.findByLabelText(
        /Minimum TMDB rating, other languages/i,
      );
      expect((bar as HTMLInputElement).value).toBe("7.5");
    });

    it("saves null for the bar until the owner types one", async () => {
      // Turning the mode on must NOT write a number. Saving the derived 8.5 here would freeze the
      // bar at today's minimum rating, so later raising the minimum would silently stop moving it —
      // the setting would read as "following" while doing nothing of the sort.
      renderPanel(ON);
      await userEvent.click(
        await screen.findByRole("button", { name: "Prefer these" }),
      );
      await waitFor(() => {
        const saved = putSettings.mock.calls.at(-1)![0];
        expect(saved).toEqual({ "requests.language_mode": "prefer" });
      });
    });

    it("clearing the bar un-pins it rather than storing a zero", async () => {
      // `Number("") === 0`, and 0 is a REAL bar here — nothing can fail it. So a naive read of the
      // cleared field would silently turn "Prefer these" into "Any language" for auto-send, which
      // is the one thing this whole feature is built to distinguish.
      renderPanel({
        ...ON,
        "requests.language_mode": "prefer",
        "requests.min_rating_other": 9.1,
      });
      const bar = await screen.findByLabelText(
        /Minimum TMDB rating, other languages/i,
      );
      await userEvent.clear(bar);
      await userEvent.tab();
      await waitFor(() => {
        const saved = putSettings.mock.calls.at(-1)![0];
        expect(saved["requests.min_rating_other"]).toBeNull();
      });
      // The box goes back to showing the bar it now follows.
      expect(bar).toHaveValue(8.5);
    });

    it("hides the second bar in 'Only these', where no rating can rescue a title", async () => {
      renderPanel({ ...ON, "requests.language_mode": "only" });
      await screen.findByText("Rules for every request");
      expect(
        screen.queryByLabelText(/Minimum TMDB rating, other languages/i),
      ).toBeNull();
      expect(screen.getByLabelText("Add a language")).toBeTruthy();
    });

    it("warns that an empty list in 'Only these' requests nothing at all", async () => {
      // The inverse of the control, on a path that adds titles to Radarr — so it says so on screen
      // rather than leaving the owner to discover a silent night.
      renderPanel({
        ...ON,
        "requests.language_mode": "only",
        "requests.preferred_languages": [],
      });
      expect(
        await screen.findByText(/will never ask for anything/i),
      ).toBeTruthy();
    });

    it("warns differently in 'Prefer these', where an empty list raises the bar on everything", async () => {
      renderPanel({
        ...ON,
        "requests.language_mode": "prefer",
        "requests.preferred_languages": [],
      });
      expect(
        await screen.findByText(/can identify a language for counts as another language/i),
      ).toBeTruthy();
      expect(screen.queryByText(/never ask for anything/i)).toBeNull();
    });

    it("keeps the language picker to its own width, not the whole panel", async () => {
      // The bug this pins: `selectClass` hardcodes `w-full`, and appending `w-auto` does not undo it
      // — both utilities sit in the same Tailwind layer, so the winner is whichever comes later in
      // the generated stylesheet, not in the attribute. A two-letter choice spanned the whole panel.
      renderPanel({ ...ON, "requests.language_mode": "prefer" });
      const picker = await screen.findByLabelText("Add a language");
      expect(picker.className).not.toMatch(/\bw-full\b/);
      expect(picker.className).toMatch(/\bw-auto\b/);
    });

    it("adds a language and saves it", async () => {
      renderPanel({ ...ON, "requests.language_mode": "prefer" });
      await userEvent.selectOptions(
        await screen.findByLabelText("Add a language"),
        "ja",
      );
      await waitFor(() => {
        const saved = putSettings.mock.calls.at(-1)![0];
        expect(saved["requests.preferred_languages"]).toEqual(["en", "ja"]);
      });
    });

    it("says a bar below the minimum rating can never apply", async () => {
      renderPanel({
        ...ON,
        "requests.language_mode": "prefer",
        "requests.min_rating": 8,
        "requests.min_rating_other": 7,
      });
      expect(
        await screen.findByText(/it never applies/i),
      ).toBeTruthy();
    });
  });

  describe("choosing where requests go", () => {
    /** Requests on, routed through a CONNECTED Overseerr (a saved key reads back redacted). */
    const VIA_SEERR: Settings = {
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
      "requests.overseerr.apikey": "•••••",
    };

    it("shows Radarr and Sonarr by default", async () => {
      renderPanel({ "requests.enabled": true, "requests.radarr.url": "http://radarr:7878", "requests.radarr.apikey": "•••••" });
      expect(await screen.findByText("Radarr")).toBeTruthy();
      expect(screen.getByText("Sonarr")).toBeTruthy();
      expect(screen.queryByLabelText("Request as")).toBeNull();
    });

    it("swaps the two Arr cards for one Overseerr card", async () => {
      renderPanel(VIA_SEERR);
      expect(await screen.findByLabelText("Request as")).toBeTruthy();
      expect(screen.queryByText("Radarr")).toBeNull();
      expect(screen.queryByText("Sonarr")).toBeNull();
    });

    it("hides both tag controls, which Overseerr's API cannot carry", async () => {
      // POST /request has no tags field at all, so leaving these on screen would offer a setting
      // that silently does nothing.
      renderPanel(VIA_SEERR);
      expect(await screen.findByLabelText("Request as")).toBeTruthy();
      expect(screen.queryByLabelText("Tag added items")).toBeNull();
      expect(screen.queryByLabelText("Also tag by person")).toBeNull();
    });

    it("keeps the guardrails on both routes — they are Shortlist's, not the app's", async () => {
      renderPanel(VIA_SEERR);
      expect(await screen.findByText("Rules for every request")).toBeTruthy();
    });

    it("offers the way to a review queue, without restating what the dropdown said", async () => {
      renderPanel(VIA_SEERR);
      const picker = (await screen.findByLabelText(
        "Request as",
      )) as HTMLSelectElement;
      // Wait for the fetched list FIRST. The label exists on first paint, so asserting off
      // `findByLabelText` alone reads the screen before it knows which account it is describing —
      // the same early-read trap in its presence form.
      await screen.findByRole("option", { name: /Shortlist: requests wait/ });

      expect(
        screen.getByText(/Want to check them in Overseerr/),
      ).toBeTruthy();
      await userEvent.selectOptions(picker, "4");
      await waitFor(() => {
        const saved = putSettings.mock.calls.at(-1)![0];
        expect(saved["requests.overseerr.request_as_user_id"]).toBe(4);
      });
    });

    it("saves the target when it is switched", async () => {
      renderPanel({ "requests.enabled": true });
      await userEvent.click(
        await screen.findByRole("button", { name: "Overseerr / Jellyseerr" }),
      );
      await waitFor(() => {
        const saved = putSettings.mock.calls.at(-1)![0];
        expect(saved["requests.target"]).toBe("overseerr");
      });
    });

    it("nudges to Connections when Overseerr is chosen but not connected", async () => {
      renderPanel({ "requests.enabled": true, "requests.target": "overseerr" });
      expect(
        await screen.findByText("Connect Overseerr to start requesting"),
      ).toBeTruthy();
    });
  });

  describe("when the saved account cannot be listed", () => {
    const VIA_BROKEN_SEERR: Settings = {
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
      "requests.overseerr.apikey": "•••••",
      "requests.overseerr.request_as_user_id": 4,
    };

    beforeEach(() => {
      getSeerrOptions.mockRejectedValue(new Error("unreachable"));
    });

    it("keeps the picker usable rather than hiding it behind the error", async () => {
      // Hiding it left an owner whose instance was briefly down unable to change the setting at
      // all — including putting it back to the server default.
      renderPanel(VIA_BROKEN_SEERR);
      expect(await screen.findByText(/Couldn.t reach Overseerr/i)).toBeTruthy();
      expect(screen.getByLabelText("Request as")).toBeTruthy();
    });

    it("names a saved account that Overseerr no longer lists", async () => {
      // Same trap as the unreachable case, reached a different way: the account was deleted in
      // Overseerr, so the list loads FINE and simply lacks it. Keying the fallback on the error
      // flag would have covered only half of this.
      getSeerrOptions.mockResolvedValue({
        users: [
          {
            id: 1,
            name: "serverowner",
            auto_approve_movies: true,
            auto_approve_tv: true,
            is_plex_user: true,
          },
        ],
        default_user_id: 1,
      });
      renderPanel(VIA_BROKEN_SEERR);
      expect(
        await screen.findByRole("option", { name: /Account #4/ }),
      ).toBeTruthy();
      expect(
        (screen.getByLabelText("Request as") as HTMLSelectElement).value,
      ).toBe("4");
    });

    it("still shows the saved account rather than silently reading as the default", async () => {
      // The select would otherwise fall back to its first option, misreport the saved value, and
      // then have autosave WRITE that back.
      renderPanel(VIA_BROKEN_SEERR);
      // Wait for the FAILURE to land, not merely for the label: while the fetch is still pending
      // the fallback option does not exist yet and the select genuinely does read "0". Asserting
      // before then measures the loading state and calls it the bug.
      expect(
        await screen.findByRole("option", { name: /Account #4/ }),
      ).toBeTruthy();
      const picker = screen.getByLabelText("Request as") as HTMLSelectElement;
      expect(picker.value).toBe("4");
    });
  });

  describe("saying what will actually happen", () => {
    const VIA_SEERR: Settings = {
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
      "requests.overseerr.apikey": "\u2022\u2022\u2022\u2022\u2022",
    };

    it("says each account's effect in the dropdown, not just its name", async () => {
      // The difference between "filed for you to look at" and "already downloading" is a property
      // of the account, so it belongs where the account is chosen.
      renderPanel(VIA_SEERR);
      expect(
        await screen.findByRole("option", {
          name: /Shortlist: requests wait for approval/,
        }),
      ).toBeTruthy();
      // The default account is already the first option; listing it AGAIN just asks "which of
      // these two identical lines did I want?".
      expect(
        screen.getAllByRole("option", { name: /serverowner/ }),
      ).toHaveLength(1);
    });

    it("resolves Server default to the account the API key actually is", async () => {
      // The commonest setting. Without `default_user_id` it would be an unknown, and the summary
      // would go vague on the very path most people are on.
      renderPanel(VIA_SEERR);
      expect(
        await screen.findByText(
          /approved automatically and start downloading/,
        ),
      ).toBeTruthy();
    });

    it("changes what it says when a non-approving account is picked", async () => {
      renderPanel(VIA_SEERR);
      const picker = (await screen.findByLabelText(
        "Request as",
      )) as HTMLSelectElement;
      await screen.findByRole("option", { name: /Shortlist: requests wait/ });
      await userEvent.selectOptions(picker, "4");
      expect(
        await screen.findByText(/filed in Overseerr for you to approve there/),
      ).toBeTruthy();
    });

    it("names the double-approval trap and says how to escape it", async () => {
      // Auto-send off AND an account that cannot approve = every title approved twice. Legitimate,
      // almost never deliberate, and previously silent.
      renderPanel({
        ...VIA_SEERR,
        "requests.auto_send": false,
        "requests.overseerr.request_as_user_id": 4,
      });
      expect(await screen.findByText(/approve each title twice/)).toBeTruthy();
      expect(screen.getByText(/Choose to request the strongest ones and match those numbers to your rules/)).toBeTruthy();
    });

    it("stays quiet about the trap when there is only one gate", async () => {
      renderPanel({ ...VIA_SEERR, "requests.auto_send": false });
      // Anchored on something positive first: an absence assertion that renders before the account
      // list resolves would pass against a broken screen.
      expect(
        await screen.findByText(
          /Nothing reaches Overseerr until you approve it/,
        ),
      ).toBeTruthy();
      expect(screen.queryByText(/approve each title twice/)).toBeNull();
    });

    it("spells out the setup that used to be undiscoverable", async () => {
      // Bars at the guardrails: Shortlist stops deciding and Overseerr becomes the only gate. You
      // could always do this; nothing ever said so.
      renderPanel({
        ...VIA_SEERR,
        "requests.min_demand": 2,
        "requests.min_rating": 7,
        "requests.auto_min_demand": 2,
        "requests.auto_min_rating": 7,
      });
      // Not "Nothing waits here" — max_per_run still queues the overflow, whatever the bars say.
      expect(await screen.findByText(/up to 5 per run/)).toBeTruthy();
    });

    it("still describes the Arr route in its own terms", async () => {
      renderPanel({ "requests.enabled": true });
      const summary = await screen.findByText(
        /go to Radarr or Sonarr as soon as a run finds them/,
      );
      // Scoped to the sentence, not the page: "Overseerr" legitimately appears elsewhere on the
      // Arr route — it is the other half of the chooser.
      expect(summary.textContent).not.toMatch(/Overseerr/);
    });
  });

  describe("choosing whose name requests go out under", () => {
    const VIA_SEERR: Settings = {
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
      "requests.overseerr.apikey": "\u2022\u2022\u2022\u2022\u2022",
    };

    it("offers real people, grouped after the accounts made for this", async () => {
      // They were hidden for a while, and that was wrong: on most instances every account that
      // does NOT auto-approve belongs to a person, so hiding them left owners with nothing to pick
      // and every title downloading immediately (reported on discussion #110).
      renderPanel(VIA_SEERR);
      expect(
        await screen.findByRole("option", { name: /Guest/ }),
      ).toBeTruthy();
      const groups = [...document.querySelectorAll("optgroup")].map(
        (g) => g.label,
      );
      expect(groups).toEqual([
        "Accounts made for this",
        "People on your server",
      ]);
    });

    it("says what picking a person costs THEM, at the moment it is picked", async () => {
      renderPanel({ ...VIA_SEERR, "requests.overseerr.request_as_user_id": 7 });
      const note = await screen.findByText(/count against their quota/);
      expect(note.textContent).toMatch(/Guest/);
    });

    it("says nothing of the sort for an account made for this", async () => {
      renderPanel({ ...VIA_SEERR, "requests.overseerr.request_as_user_id": 4 });
      expect(
        await screen.findByRole("option", { name: /Shortlist: requests wait/ }),
      ).toBeTruthy();
      expect(screen.queryByText(/count against their quota/)).toBeNull();
    });
  });
});

function CurrentSettingsLocation() {
  const location = useLocation();
  return <output aria-label="Current settings URL">{location.pathname}{location.search}{location.hash}</output>;
}

const CONNECTION_SHORTCUTS: { label: string; hash: string; target: string; button: string; index: number; connectedMdblist?: boolean; connectedSonarr?: boolean }[] = [
  { label: "Arr missing-connection prompt", hash: "#requests", target: "arr", button: "Go to Connections", index: 0 },
  { label: "Radarr setup beside a connected Sonarr", hash: "#request-filing", target: "arr", button: "Go to Connections", index: 0, connectedSonarr: true },
  { label: "Overseerr missing-connection prompt", hash: "#requests", target: "overseerr", button: "Go to Connections", index: 0 },
  { label: "MDBList setup", hash: "#request-min-rating", target: "arr", button: "Set up MDBList in Connections", index: 0 },
  { label: "existing MDBList connection", hash: "#request-min-rating", target: "arr", button: "Connections", index: 0, connectedMdblist: true },
];

describe("Requests connection shortcuts across the Settings tabs", () => {
  afterEach(() => localStorage.clear());

  it.each(CONNECTION_SHORTCUTS)("opens Connections from $label and retains the Requests provider", async ({ hash, target, button, index, connectedMdblist, connectedSonarr }) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const settings: Settings = { "requests.enabled": true, "requests.target": target, "requests.rating_source": "imdb",
      ...(connectedMdblist ? { "requests.mdblist.apikey": "•••••" } : {}),
      ...(connectedSonarr ? { "requests.sonarr.url": "http://sonarr:8989", "requests.sonarr.apikey": "•••••" } : {}) };
    // Coming back by the tab opens Basics once the intro has been read.
    localStorage.setItem("shortlist.requests.intro-read", "1");
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/settings/requests?view=sections${hash}`]}>
      <CurrentSettingsLocation />
      <Routes>
        <Route path="/settings/:tab?" element={<SettingsTabs content={{ connections: <p>Connection controls</p>, requests: <RequestsTab settings={settings} />, system: null }} />} />
      </Routes>
    </MemoryRouter></QueryClientProvider>);
    const provider = screen.getByRole("button", { name: target === "overseerr" ? "Overseerr / Jellyseerr" : "Radarr & Sonarr", hidden: true });
    await userEvent.click(screen.getAllByRole("button", { name: button })[index]!);
    await waitFor(() => expect(screen.getByLabelText("Current settings URL")).toHaveTextContent("/settings/connections?view=sections#connections"));
    expect(screen.getByText("Connection controls")).toBeVisible();
    expect(provider).not.toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: "Requests" }));
    expect(provider).toBeVisible();
    expect(provider).toHaveAttribute("aria-pressed", "true");
  });
});

describe("turning requests on", () => {
  beforeEach(() => {
    putSettings.mockClear();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  /** Fake from here, so the autosave's wait can be skipped over. */
  const onFakeTimers = () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  };
  const pastTheAutosave = () => act(() => vi.advanceTimersByTimeAsync(900));

  const flip = () => userEvent.click(screen.getByLabelText("Find missing titles"));

  it("asks who approves first, and saves nothing until that is answered", async () => {
    renderPanel({ "requests.max_per_run": 3 });
    const user = onFakeTimers();
    await user.click(screen.getByLabelText("Find missing titles"));

    expect(screen.getByRole("radio", { name: /Ask me first/ })).toBeChecked();
    expect(screen.getByText(/that 3 people want go to Radarr or Sonarr by themselves, up to 3 a run/)).toBeInTheDocument();
    await pastTheAutosave();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("can be backed out of with nothing saved", async () => {
    renderPanel();
    const user = onFakeTimers();
    await user.click(screen.getByLabelText("Find missing titles"));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("button", { name: "Switch on requests" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Find missing titles")).not.toBeChecked();
    await pastTheAutosave();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it("sends titles by itself only when the owner picks that", async () => {
    renderPanel({ "requests.auto_send": false });
    await flip();
    await userEvent.click(screen.getByRole("radio", { name: /Send them for me/ }));
    await userEvent.click(screen.getByRole("button", { name: "Switch on requests" }));

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings.mock.calls.at(-1)?.[0]).toEqual({ "requests.enabled": true, "requests.auto_send": true });
  });
});
