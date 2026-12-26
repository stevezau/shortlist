/**
 * A row's own Sonarr/Radarr settings in the row editor.
 *
 * The two behaviours worth pinning are both about what is NOT shown: a shared row can never surface
 * a missing title, so offering it these controls would be offering something silently ignored; and a
 * field that inherits must show the global rather than a value the row does not actually have.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  RowRequestSettings,
  type RowRequestInput,
} from "@/components/rows/fields/row-request-settings";
import type * as ApiModule from "@/lib/api";
import type { PlexLibrary, Settings } from "@/lib/types";
import { overrideName } from "@/test/support/override-name";

const { getArrOptions } = vi.hoisted(() => ({ getArrOptions: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, getArrOptions } };
});

const INHERITS: RowRequestInput = {
  req_min_rating: null,
  req_min_demand: null,
  req_min_year: null,
  req_max_year: null,
  req_auto_send: null,
  req_auto_user_tag: null,
  req_max_per_row: null,
  req_radarr_root_folder: null,
  req_radarr_quality_profile_id: null,
  req_sonarr_root_folder: null,
  req_sonarr_quality_profile_id: null,
  req_sonarr_monitor: null,
  req_season_count: null,
  req_language_mode: null,
  req_preferred_languages: null,
  req_min_rating_other: null,
  req_skip_library_keys: null,
  request_tag: "",
};

const SETTINGS = {
  "requests.enabled": true,
  "requests.min_rating": 7.3,
  "requests.min_demand": 2,
  "requests.max_per_run": 10,
  "requests.auto_send": true,
  "requests.radarr.root_folder": "/data/Movies",
  "requests.sonarr.monitor": "all",
  "requests.auto_user_tag": true,
  "requests.language_mode": "prefer",
  "requests.preferred_languages": ["en"],
  "requests.min_rating_other": null,
} as unknown as Settings;

function renderSection(
  input: Partial<RowRequestInput> = {},
  {
    requestsEnabled = true,
    target = "arr",
    radarrReady = true,
    sonarrReady = true,
    media = "both",
    audienceSize = null,
    libraries = null,
    settings = SETTINGS,
    live = false,
  }: {
    requestsEnabled?: boolean;
    target?: "arr" | "overseerr";
    radarrReady?: boolean;
    sonarrReady?: boolean;
    media?: "movie" | "show" | "both";
    audienceSize?: number | null;
    libraries?: PlexLibrary[] | null;
    settings?: Settings;
    /** Feed each change back into the section, as the row editor does. */
    live?: boolean;
  } = {},
) {
  const set = vi.fn();
  function Editor() {
    const [draft, setDraft] = useState<RowRequestInput>({ ...INHERITS, ...input });
    return (
      <RowRequestSettings
        input={draft}
        set={(patch) => {
          set(patch);
          if (live) setDraft((current) => ({ ...current, ...patch }));
        }}
        settings={settings}
        requestsEnabled={requestsEnabled}
        target={target}
        radarrReady={radarrReady}
        sonarrReady={sonarrReady}
        media={media}
        audienceSize={audienceSize}
        libraries={libraries}
      />
    );
  }
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Editor />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return set;
}

/** Radarr's group is anchored by its root-folder field; Sonarr's by its folder OR monitor field —
 *  both are hidden together, so either is proof the whole group is there. */
function radarrShown() {
  return screen.queryByLabelText(overrideName(/where films from this row land/)) !== null;
}
function sonarrShown() {
  return (
    screen.queryByLabelText(overrideName(/where shows from this row land/)) !== null
  );
}
function tagShown() {
  return (
    screen.queryByLabelText(overrideName(/tag requests with who/)) !==
    null
  );
}

describe("RowRequestSettings", () => {
  it("names the global each field is inheriting, not a value the row does not have", () => {
    renderSection();
    expect(screen.getByText(/at least 7.3/)).toBeInTheDocument();
    expect(screen.getByText(/2 people/)).toBeInTheDocument();
    expect(screen.getByText(/\/data\/Movies/)).toBeInTheDocument();
  });

  it("describes the run cap as shared rather than offering to raise it", () => {
    // A row may only ever take LESS of the run's cap. Phrasing it as this row's own limit would
    // invite someone to raise it and quietly get nothing.
    renderSection();
    expect(
      screen.getByText(/up to 10 per run, shared between rows/),
    ).toBeInTheDocument();
  });

  it("hides the control until the row stops inheriting", () => {
    renderSection();
    expect(screen.queryByLabelText("Earliest release year")).toBeNull();
  });

  it("shows the control once the row overrides", () => {
    renderSection({ req_min_year: 2020, req_max_year: 0 });
    expect(screen.getByLabelText("Earliest release year")).toHaveValue(2020);
  });

  it.each([
    [/minimum rating/, { "requests.min_rating": 7.3 }, { req_min_rating: 7.3 }],
    [/how many people must want it/, { "requests.min_demand": 2 }, { req_min_demand: 2 }],
    [
      /release years/,
      { "requests.min_year": 1990, "requests.max_year": 2010 },
      { req_min_year: 1990, req_max_year: 2010 },
    ],
    [/how many this row may ask for/, { "requests.max_per_run": 12 }, { req_max_per_row: 12 }],
    [/approval/, { "requests.auto_send": true }, { req_auto_send: true }],
    [/approval/, { "requests.auto_send": false }, { req_auto_send: false }],
    [/tag requests with who/, { "requests.auto_user_tag": true }, { req_auto_user_tag: true }],
    [
      /how much of a show/,
      { "requests.sonarr.monitor": "all", "requests.season_count": 1 },
      { req_sonarr_monitor: "all", req_season_count: 1 },
    ],
    [
      /how much of a show/,
      { "requests.sonarr.monitor": "lastSeason", "requests.season_count": 3 },
      { req_sonarr_monitor: "lastSeason", req_season_count: 3 },
    ],
    [
      /language/,
      { "requests.language_mode": "only", "requests.preferred_languages": ["ko", "ja"] },
      { req_language_mode: "only", req_preferred_languages: ["ko", "ja"] },
    ],
    [
      /language/,
      { "requests.language_mode": "any", "requests.preferred_languages": ["en"] },
      { req_language_mode: "any", req_preferred_languages: ["en"] },
    ],
  ])("overriding %s starts on the server's value, so nothing changes yet", async (field, settings, expected) => {
    // A concrete value, not null: null would render "inheriting" again on the next paint.
    const set = renderSection({}, { settings: { ...SETTINGS, ...settings } });
    await userEvent.click(screen.getByLabelText(overrideName(field)));
    expect(set).toHaveBeenCalledWith(expected);
  });

  it("turning it back on clears to null so the row inherits again", async () => {
    const set = renderSection({ req_min_rating: 6 });
    await userEvent.click(
      screen.getByLabelText(overrideName(/minimum rating/)),
    );
    expect(set).toHaveBeenCalledWith({ req_min_rating: null });
  });

  it("says a zero row cap means it never asks on its own", () => {
    renderSection({ req_max_per_row: 0 });
    expect(
      screen.getByText(/never asks for anything on its own/),
    ).toBeInTheDocument();
  });

  it.each([
    ["arr", "Sonarr/Radarr"],
    ["overseerr", "Overseerr"],
  ] as const)("says automatic picks on the %s route go to %s", (target, destination) => {
    renderSection({}, { target });
    expect(screen.getByText(`Automatic sends this row's strongest picks straight to ${destination}. Otherwise they wait in Requests.`)).toBeInTheDocument();
  });

  describe("where this row's films land", () => {
    beforeEach(() => {
      getArrOptions.mockReset();
      getArrOptions.mockResolvedValue({
        quality_profiles: [{ id: 4, name: "HD-1080p" }],
        root_folders: [{ id: 1, path: "/data/Kids Movies" }],
      });
    });
    const films = { media: "movie", live: true } as const;
    const folder = () => screen.getByLabelText("Radarr folder");
    const profile = () => screen.getByLabelText("Radarr quality profile");

    it("offers the app's own folders and profiles, and writes nothing until one is chosen", async () => {
      const set = renderSection({}, films);
      await userEvent.click(screen.getByLabelText(overrideName(/where films from this row land/)));
      await screen.findByRole("option", { name: "HD-1080p" });

      expect(set).not.toHaveBeenCalled();
      expect(folder()).toHaveDisplayValue("Same as Settings");
      await userEvent.selectOptions(profile(), "HD-1080p");
      expect(set).toHaveBeenLastCalledWith({ req_radarr_quality_profile_id: 4 });
      await userEvent.selectOptions(folder(), "/data/Kids Movies");
      expect(set).toHaveBeenLastCalledWith({ req_radarr_root_folder: "/data/Kids Movies" });
    });

    it("says server default until a folder or profile is chosen, with the pickers open", async () => {
      renderSection({}, films);
      await userEvent.click(screen.getByLabelText(overrideName(/where films from this row land/)));
      await screen.findByRole("option", { name: "HD-1080p" });
      const badges = () => screen.queryAllByText("overridden here");

      expect(folder()).toBeInTheDocument();
      expect(badges()).toHaveLength(0);
      await userEvent.selectOptions(profile(), "HD-1080p");
      expect(badges()).toHaveLength(1);
      await userEvent.selectOptions(profile(), "Same as Settings");
      expect(badges()).toHaveLength(0);
      expect(profile()).toHaveDisplayValue("Same as Settings");
    });

    it("keeps the pickers on screen when the last choice goes back to the server's", async () => {
      const set = renderSection({ req_radarr_root_folder: "/data/Kids Movies" }, films);
      await screen.findByRole("option", { name: "/data/Kids Movies" });

      await userEvent.selectOptions(folder(), "Same as Settings");

      expect(set).toHaveBeenLastCalledWith({ req_radarr_root_folder: null });
      expect(folder()).toHaveDisplayValue("Same as Settings");
    });

    it("shows a saved folder and profile Radarr no longer offers", async () => {
      renderSection({ req_radarr_root_folder: "/data/Gone", req_radarr_quality_profile_id: 9 }, films);
      await screen.findByRole("option", { name: "HD-1080p" });

      expect(folder()).toHaveDisplayValue("/data/Gone (no longer available)");
      expect(profile()).toHaveDisplayValue("Profile #9 (no longer available)");
    });

    it("keeps the saved choice when Radarr cannot be reached", async () => {
      getArrOptions.mockRejectedValue(new Error("down"));
      renderSection({ req_radarr_root_folder: "/data/Gone", req_radarr_quality_profile_id: 9 }, films);

      expect(await screen.findByText(/Couldn.t reach Radarr/)).toBeInTheDocument();
      expect(folder()).toHaveDisplayValue("/data/Gone");
      expect(profile()).toHaveDisplayValue("Profile #9");
    });

    it("goes back to inheriting when the row resets the field", async () => {
      const set = renderSection({ req_radarr_quality_profile_id: 4 }, films);

      await userEvent.click(screen.getByLabelText(overrideName(/where films from this row land/)));

      expect(set).toHaveBeenLastCalledWith({ req_radarr_root_folder: null, req_radarr_quality_profile_id: null });
      expect(screen.queryByLabelText("Radarr folder")).toBeNull();
    });
  });

  it("names the global tag-by-person setting while the row inherits it", () => {
    renderSection();
    expect(screen.getByText(/tag by person/)).toBeInTheDocument();
    expect(
      screen.queryByLabelText("Tag this row's requests by person"),
    ).toBeNull();
  });

  it("a row opting out of tag-by-person sends false, not null", async () => {
    // null would read as "inherit" on the next paint and the global would switch it straight back on.
    const set = renderSection({ req_auto_user_tag: true });
    await userEvent.click(screen.getByLabelText("Tag this row's requests by person"));
    expect(set).toHaveBeenCalledWith({ req_auto_user_tag: false });
  });

  it("a row can opt IN to tag-by-person while the global is off", async () => {
    const set = renderSection(
      { req_auto_user_tag: false },
      { settings: { ...SETTINGS, "requests.auto_user_tag": false } as Settings },
    );
    await userEvent.click(
      screen.getByLabelText("Tag this row's requests by person"),
    );
    expect(set).toHaveBeenCalledWith({ req_auto_user_tag: true });
  });

  it("names the global amount-of-a-show in Sonarr's own words while inheriting", () => {
    // Sonarr's label, not ours: someone comparing this row with Sonarr's Add Series screen must not
    // have to work out which of our words means which of theirs.
    renderSection();
    expect(screen.getByText(/Every season/)).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("says what the chosen mode actually downloads", async () => {
    const set = renderSection({ req_sonarr_monitor: "firstSeason" });
    expect(screen.getByText(/Season 1 only/)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Add unmonitored" }),
    );
    expect(set).toHaveBeenCalledWith({
      req_sonarr_monitor: "none",
      req_season_count: 1,
    });
  });

  it("offers the seasons override on the Overseerr route too", () => {
    renderSection({}, { target: "overseerr" });
    expect(
      screen.getByLabelText(overrideName(/how much of a show/)),
    ).toBeInTheDocument();
  });

  it("hides the seasons override for a movie-only row", () => {
    renderSection({}, { media: "movie" });
    expect(
      screen.queryByLabelText(overrideName(/how much of a show/)),
    ).toBeNull();
  });

  it("names the global start and count while inheriting", () => {
    renderSection(
      {},
      {
        settings: {
          ...SETTINGS,
          "requests.sonarr.monitor": "firstSeason",
          "requests.season_count": 2,
        } as Settings,
      },
    );
    expect(screen.getByText(/First seasons · 2/)).toBeInTheDocument();
  });

  it("returning to the global clears both the mode and the count", async () => {
    const set = renderSection({
      req_sonarr_monitor: "lastSeason",
      req_season_count: 3,
    });
    await userEvent.click(
      screen.getByLabelText(overrideName(/how much of a show/)),
    );
    expect(set).toHaveBeenCalledWith({
      req_sonarr_monitor: null,
      req_season_count: null,
    });
  });

  it("changing the count sends it with the mode", async () => {
    const set = renderSection({
      req_sonarr_monitor: "lastSeason",
      req_season_count: 2,
    });
    await userEvent.click(screen.getByRole("button", { name: "More seasons" }));
    expect(set).toHaveBeenCalledWith({
      req_sonarr_monitor: "lastSeason",
      req_season_count: 3,
    });
  });

  it("shows only that note when requests are off, and keeps every stored value", () => {
    // Fields that cannot take effect promise a behaviour; hiding them never clears what they hold.
    const set = renderSection(
      { req_max_per_row: 3, req_min_rating: 6, request_tag: "family" },
      { requestsEnabled: false, target: "arr", radarrReady: true, sonarrReady: true, media: "both" },
    );
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("spinbutton")).toBeNull();
    expect(screen.queryByText("How many this row may ask for")).toBeNull();
    expect(screen.getByText(/Requests are turned off/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Settings.*Requests/ })).toHaveAttribute("href", "/settings#requests");
    expect(set).not.toHaveBeenCalled();
  });

  it("asks its questions most-used first, with the two tags together before Radarr and Sonarr", () => {
    renderSection({}, { target: "arr", radarrReady: true, sonarrReady: true, media: "both" });
    const order = [
      "How many this row may ask for",
      "Approval",
      "Minimum rating",
      "How many people must want it",
      "Release years",
      "Language for this row",
      "Request tag (optional)",
      "Tag requests with who they're for",
      "Where films from this row land",
      "Where shows from this row land",
      "How much of a show this row grabs",
    ].map((label) => screen.getByText(label));
    for (let i = 1; i < order.length; i++) {
      expect(
        order[i - 1]!.compareDocumentPosition(order[i]!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
  });

  describe("the request tag", () => {
    it("shows the row's tag and writes what's typed", async () => {
      const set = renderSection({ request_tag: "kid" }, { target: "arr" });
      const tag = screen.getByLabelText("Request tag (optional)");
      expect(tag).toHaveValue("kid");
      expect(tag).toHaveAttribute("maxLength", "64");
      await userEvent.type(tag, "s");
      expect(set).toHaveBeenLastCalledWith({ request_tag: "kids" });
    });

    it("is not offered when Overseerr files the requests, which ignores it", () => {
      const set = renderSection({ request_tag: "family" }, { target: "overseerr" });
      expect(screen.queryByLabelText("Request tag (optional)")).toBeNull();
      expect(set).not.toHaveBeenCalled();
    });
  });

  describe("language", () => {
    it("names the global language policy, including the bar it derives", () => {
      // min_rating 7.3 + 1.5 = 8.8. The caption has to show the number the run will actually use,
      // not "follows your minimum rating" — a row editor that restates the rule answers nothing.
      renderSection();
      expect(
        screen.getByText(/prefer English, others need 8.8/),
      ).toBeInTheDocument();
    });

    it("hides the language picker while the row inherits", () => {
      renderSection();
      expect(
        screen.queryByLabelText("Add a language to this row"),
      ).not.toBeInTheDocument();
    });

    it("seeds a sensible override when the row stops inheriting", async () => {
      // Turning the toggle off must produce a row that DOES something (a null language list would
      // be a row that silently requests nothing) — but it must NOT land on "only", the one mode
      // that DISCARDS titles rather than queueing them. Flipping a toggle to see what a control
      // does should not quietly start throwing candidates away.
      const set = renderSection();
      await userEvent.click(
        screen.getByLabelText(overrideName(/language for this row/)),
      );
      expect(set).toHaveBeenCalledWith({
        req_language_mode: "prefer",
        req_preferred_languages: ["en"],
      });
    });

    it("warns differently in 'prefer', where an empty list raises the bar on everything", async () => {
      // Not the same consequence as "only", so not the same sentence: here nothing is discarded —
      // every title Shortlist can identify a language for takes the higher bar, while one it cannot
      // still goes on the ordinary one.
      renderSection({
        req_language_mode: "prefer",
        req_preferred_languages: [],
      });
      expect(
        screen.getByText(/every title counts as another language/i),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(/never ask for anything/i),
      ).not.toBeInTheDocument();
    });

    it("does not warn about an empty list when the row is inheriting one", async () => {
      // null means "use the owner's list", and the run will. Warning "this row will never ask for
      // anything" there tells the owner the opposite of what happens.
      renderSection({
        req_language_mode: "only",
        req_preferred_languages: null,
      });
      expect(
        screen.queryByText(/never ask for anything/i),
      ).not.toBeInTheDocument();
    });

    it("clears all three fields when the row goes back to inheriting", async () => {
      // Leaving a stale list or bar behind would mean a row that reads as "inherits" on screen
      // while the run still had its own values to resolve.
      const set = renderSection({
        req_language_mode: "only",
        req_preferred_languages: ["en"],
        req_min_rating_other: 9,
      });
      await userEvent.click(
        screen.getByLabelText(overrideName(/language for this row/)),
      );
      expect(set).toHaveBeenCalledWith({
        req_language_mode: null,
        req_preferred_languages: null,
        req_min_rating_other: null,
      });
    });

    it("lets a row pick its own mode", async () => {
      const set = renderSection({
        req_language_mode: "only",
        req_preferred_languages: ["en"],
      });
      await userEvent.selectOptions(
        screen.getByLabelText("Language for this row"),
        "prefer",
      );
      expect(set).toHaveBeenCalledWith({ req_language_mode: "prefer" });
    });

    it("warns when the last language is removed, as the settings screen does", async () => {
      // The settings screen already warns here. Without the same warning on the row, removing the
      // last chip leaves a row reading "Only these" with nothing listed — which the run reads as
      // "request nothing from this row", the inverse of the control and entirely silent.
      renderSection({
        req_language_mode: "only",
        req_preferred_languages: [],
      });
      expect(
        screen.getByText(/this row will never ask for anything/i),
      ).toBeInTheDocument();
    });

    it("adds and removes languages on the row", async () => {
      const set = renderSection({
        req_language_mode: "only",
        req_preferred_languages: ["en"],
      });
      await userEvent.selectOptions(
        screen.getByLabelText("Add a language to this row"),
        "ja",
      );
      expect(set).toHaveBeenCalledWith({
        req_preferred_languages: ["en", "ja"],
      });

      await userEvent.click(screen.getByLabelText(/Remove English/));
      expect(set).toHaveBeenCalledWith({ req_preferred_languages: [] });
    });
  });

  describe("visibility by target, readiness and media", () => {
    it("hides Radarr, Sonarr and the tag switch entirely when the target is Overseerr", () => {
      renderSection(
        {},
        { target: "overseerr", radarrReady: true, sonarrReady: true, media: "both" },
      );
      expect(radarrShown()).toBe(false);
      expect(sonarrShown()).toBe(false);
      expect(tagShown()).toBe(false);
    });

    it("hides Radarr when Radarr isn't set up, and leaves Sonarr and the tag alone", () => {
      renderSection(
        {},
        { target: "arr", radarrReady: false, sonarrReady: true, media: "both" },
      );
      expect(radarrShown()).toBe(false);
      expect(sonarrShown()).toBe(true);
      expect(tagShown()).toBe(true);
    });

    it("hides Sonarr when Sonarr isn't set up, and leaves Radarr and the tag alone", () => {
      renderSection(
        {},
        { target: "arr", radarrReady: true, sonarrReady: false, media: "both" },
      );
      expect(radarrShown()).toBe(true);
      expect(sonarrShown()).toBe(false);
      expect(tagShown()).toBe(true);
    });

    it("hides Radarr on a shows-only row, even though Radarr itself is ready", () => {
      renderSection(
        {},
        { target: "arr", radarrReady: true, sonarrReady: true, media: "show" },
      );
      expect(radarrShown()).toBe(false);
      expect(sonarrShown()).toBe(true);
    });

    it("hides Sonarr on a movies-only row, even though Sonarr itself is ready", () => {
      renderSection(
        {},
        { target: "arr", radarrReady: true, sonarrReady: true, media: "movie" },
      );
      expect(radarrShown()).toBe(true);
      expect(sonarrShown()).toBe(false);
    });

    it("shows both when the target is arr, both apps are ready and the row is both media", () => {
      renderSection(
        {},
        { target: "arr", radarrReady: true, sonarrReady: true, media: "both" },
      );
      expect(radarrShown()).toBe(true);
      expect(sonarrShown()).toBe(true);
      expect(tagShown()).toBe(true);
    });
  });

  describe("the one-person demand warning", () => {
    it("warns when only one person gets the row but it asks for more than one vote", () => {
      renderSection({ req_min_demand: 2 }, { audienceSize: 1 });
      expect(
        screen.getByText(/never asks for anything/),
      ).toBeInTheDocument();
    });

    it("says nothing when the lone person's row only needs their own vote", () => {
      renderSection({ req_min_demand: 1 }, { audienceSize: 1 });
      expect(screen.queryByText(/never asks for anything/)).toBeNull();
    });

    it("warns a row that inherits a server-wide demand above one", () => {
      // SETTINGS asks for 2 people; the row sets nothing of its own.
      renderSection({}, { audienceSize: 1 });
      expect(screen.getByText(/never asks for anything/)).toBeInTheDocument();
    });

    it("says nothing once a second person could also want it", () => {
      renderSection({ req_min_demand: 2 }, { audienceSize: 2 });
      expect(screen.queryByText(/never asks for anything/)).toBeNull();
    });
  });

  describe("toggles are switches, not checkboxes", () => {
    it("renders no raw checkbox inputs", () => {
      renderSection({ req_auto_send: true, req_auto_user_tag: true });
      expect(document.querySelectorAll('input[type="checkbox"]')).toHaveLength(0);
      expect(screen.getAllByRole("switch").length).toBeGreaterThan(0);
    });
  });

  describe("which libraries get requests (#169)", () => {
    const MOVIES = { key: "1", title: "Movies", type: "movie" } as PlexLibrary;
    const KIDS = { key: "2", title: "Kids Movies", type: "movie" } as PlexLibrary;
    const SHOWS = { key: "3", title: "TV Shows", type: "show" } as PlexLibrary;
    const NOTE_PARTIAL = /Titles already waiting in your inbox stay there/;
    const NOTE_ALL = /With every library off, this row asks for nothing/;

    it("shows every library switched on by default, each with its own label", () => {
      renderSection({}, { libraries: [MOVIES, SHOWS] });
      expect(screen.getByRole("switch", { name: /Movies/ })).toBeChecked();
      expect(screen.getByRole("switch", { name: /TV Shows/ })).toBeChecked();
      expect(screen.getByText("Asks Radarr")).toBeInTheDocument();
      expect(screen.getByText("Asks Sonarr")).toBeInTheDocument();
      expect(screen.queryByText(NOTE_PARTIAL)).toBeNull();
      expect(screen.queryByText(NOTE_ALL)).toBeNull();
    });

    it("names Overseerr as where every library's requests go on that route", () => {
      renderSection({}, { libraries: [MOVIES, SHOWS], target: "overseerr" });
      expect(screen.getAllByText("Asks Overseerr")).toHaveLength(2);
      expect(screen.queryByText("Asks Radarr")).toBeNull();
    });

    it("renders nothing for this field while the libraries are loading", () => {
      renderSection({}, { libraries: null });
      expect(screen.queryByText("Which libraries get requests")).toBeNull();
      expect(radarrShown()).toBe(true);
      expect(sonarrShown()).toBe(true);
    });

    it("writes the skipped key when a library is turned off", async () => {
      const user = userEvent.setup();
      const set = renderSection({}, { libraries: [MOVIES, SHOWS] });
      await user.click(screen.getByRole("switch", { name: /TV Shows/ }));
      expect(set).toHaveBeenCalledWith({ req_skip_library_keys: ["3"] });
    });

    it("writes null when the last skipped library is turned back on", async () => {
      const user = userEvent.setup();
      const set = renderSection(
        { req_skip_library_keys: ["3"] },
        { libraries: [MOVIES, SHOWS] },
      );
      expect(screen.getByRole("switch", { name: /TV Shows/ })).not.toBeChecked();
      await user.click(screen.getByRole("switch", { name: /TV Shows/ }));
      expect(set).toHaveBeenCalledWith({ req_skip_library_keys: null });
    });

    it("keeps a stored key that is no longer one of the row's libraries", async () => {
      const user = userEvent.setup();
      const set = renderSection(
        { req_skip_library_keys: ["99"] },
        { libraries: [MOVIES, SHOWS] },
      );
      expect(screen.queryByText(NOTE_PARTIAL)).toBeNull();
      await user.click(screen.getByRole("switch", { name: /TV Shows/ }));
      expect(set).toHaveBeenCalledWith({ req_skip_library_keys: ["99", "3"] });
    });

    it("tells you the inbox keeps its waiting titles when some, not all, are off", () => {
      renderSection({ req_skip_library_keys: ["2"] }, { libraries: [MOVIES, KIDS] });
      expect(screen.getByText(NOTE_PARTIAL)).toBeInTheDocument();
      expect(screen.queryByText(NOTE_ALL)).toBeNull();
    });

    it("says the row asks for nothing when every library is off", () => {
      renderSection({ req_skip_library_keys: ["1", "3"] }, { libraries: [MOVIES, SHOWS] });
      expect(screen.getByText(NOTE_ALL)).toBeInTheDocument();
      expect(screen.queryByText(NOTE_PARTIAL)).toBeNull();
    });

    it("handles a row with a single library", () => {
      renderSection({ req_skip_library_keys: ["1"] }, { libraries: [MOVIES] });
      expect(screen.getByRole("switch", { name: /Movies/ })).not.toBeChecked();
      expect(screen.getByText(NOTE_ALL)).toBeInTheDocument();
    });

    it("hides the Radarr fields when no enabled library is a movie library", () => {
      renderSection({ req_skip_library_keys: ["1", "2"] }, { libraries: [MOVIES, KIDS, SHOWS] });
      expect(radarrShown()).toBe(false);
      expect(sonarrShown()).toBe(true);
    });

    it("keeps the Radarr fields while one movie library is still on", () => {
      renderSection({ req_skip_library_keys: ["2"] }, { libraries: [MOVIES, KIDS, SHOWS] });
      expect(radarrShown()).toBe(true);
    });

    it("hides the Sonarr fields and the season choice when no enabled library is a show library", () => {
      renderSection({ req_skip_library_keys: ["3"] }, { libraries: [MOVIES, SHOWS] });
      expect(sonarrShown()).toBe(false);
      expect(screen.queryByText("How much of a show this row grabs")).toBeNull();
      expect(radarrShown()).toBe(true);
    });

    it("keeps today's field hiding when the libraries are not known", () => {
      renderSection({ req_skip_library_keys: ["3"] }, { libraries: null, media: "movie" });
      expect(sonarrShown()).toBe(false);
      expect(radarrShown()).toBe(true);
    });
  });

  it("fires no onChange on mount", () => {
    const set = renderSection();
    expect(set).not.toHaveBeenCalled();
  });
});

describe("RowRequestSettings number boxes", () => {
  it("leaves a cleared demand box alone until a number is finished", async () => {
    // Writing each keystroke snapped an emptied box to 1, so typing 3 next gave 13.
    const set = renderSection({ req_min_demand: 2 });
    const box = screen.getByRole("spinbutton", { name: /how many people must want it/i });

    await userEvent.clear(box);
    await userEvent.type(box, "3");
    expect(box).toHaveValue(3);
    expect(set).not.toHaveBeenCalled();
    await userEvent.tab();

    expect(set).toHaveBeenCalledTimes(1);
    expect(set).toHaveBeenCalledWith({ req_min_demand: 3 });
  });

  it("holds a rating and a row cap to what the server accepts", async () => {
    const set = renderSection({ req_min_rating: 6, req_max_per_row: 3 });

    const rating = screen.getByRole("spinbutton", { name: /minimum rating/i });
    await userEvent.clear(rating);
    await userEvent.type(rating, "75{Enter}");
    const cap = screen.getByRole("spinbutton", { name: /how many this row may ask for/i });
    await userEvent.clear(cap);
    await userEvent.type(cap, "500{Enter}");

    expect(set).toHaveBeenCalledWith({ req_min_rating: 10 });
    expect(set).toHaveBeenCalledWith({ req_max_per_row: 100 });
  });
});
