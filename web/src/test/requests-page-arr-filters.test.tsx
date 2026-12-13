import { candidate, renderPage, pickPerson, openFilters, toolbar, listRequests, sendRequests, restoreRequests, getSettings, getUsers, getArrStatus } from "@/test/requests-page-support";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

describe("RequestsPage — what Sonarr/Radarr has", () => {
  beforeEach(() => {
    listRequests.mockReset();
    sendRequests.mockClear();
    getSettings.mockResolvedValue({ "requests.enabled": true });
    getUsers.mockResolvedValue([]);
    getArrStatus.mockReset();
  });

  it("says it is checking while the first lookup is in flight", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    // Never resolves: the state under test is the one that used to be invisible.
    getArrStatus.mockReturnValue(new Promise(() => {}));
    renderPage();

    await screen.findByText("Dune");
    expect(await screen.findByText(/Checking/i)).toBeInTheDocument();
  });

  it("shows what the app reported once the lookup lands", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "downloaded" },
      radarr: "ok",
      sonarr: "off",
    });
    renderPage();

    expect(await screen.findByText("Downloaded")).toBeInTheDocument();
    expect(screen.queryByText(/Checking/i)).toBeNull();
  });

  it("names an app it couldn't reach instead of drawing nothing", async () => {
    // The bug: a failed lookup is swallowed server-side so one app being down can't blank the
    // other, which left an unreachable Radarr looking exactly like "Radarr tracks none of these".
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "unreachable",
      sonarr: "ok",
    });
    renderPage();

    expect(await screen.findByText(/Can.t reach Radarr/i)).toBeInTheDocument();
  });

  it("blames only the app that is down, per title", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
      }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: { "2": "downloading" },
      radarr: "unreachable",
      sonarr: "ok",
    });
    renderPage();

    // The film says Radarr is down; the show, served by a healthy Sonarr, just reports its status.
    expect(await screen.findByText(/Can.t reach Radarr/i)).toBeInTheDocument();
    expect(screen.queryByText(/Can.t reach Sonarr/i)).toBeNull();
    expect(screen.getByText("Downloading")).toBeInTheDocument();
  });

  it("calls the exclusion a blocklist on the Overseerr route", async () => {
    // The app NAME was made route-aware; the concept was not. Naming Overseerr and then calling its
    // blocklist an "import exclusion" sends the owner looking for a screen it does not have — and
    // the whole-page Radarr/Sonarr assertion cannot catch it, because the sentence contains neither
    // word and nothing else renders an excluded row on this route.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", excluded: true }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText(/calls it a blocklist/)).toBeTruthy();
    expect(screen.queryByText(/import exclusion/)).toBeNull();
  });

  it("still calls it an import exclusion on the Arr route", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", excluded: true }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "ok",
      overseerr: "off",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr.test",
    });
    renderPage();

    expect(
      await screen.findByText(/calls it an import exclusion/),
    ).toBeTruthy();
  });

  it("says a pending request is waiting for a person, not searching", async () => {
    // "Searching" is right for an Arr that is monitoring and hunting. On this route PENDING means
    // the request is sitting in Overseerr waiting for someone to approve it — the one state here
    // the owner can actually act on, so it must not read as the machine already working.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "awaiting_approval" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText("Waiting for approval")).toBeInTheDocument();
    expect(screen.queryByText("Searching")).toBeNull();
  });

  it("puts the remedy for a stuck status behind a button, not behind hover", async () => {
    // 246 characters of "here is what to do about it" lived in a `title` and nowhere else, on one
    // of the two statuses an owner most needs explained (audit finding, Sep 2026). A hover-only
    // explanation does not exist on a phone, and this app is read on one.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "awaiting_approval" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    expect(await screen.findByText("Waiting for approval")).toBeInTheDocument();
    // Shut to begin with — it is an explanation, not a warning.
    expect(screen.queryByText(/Overseerr is holding it/)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /^Why\?$/ }));

    expect(screen.getByText(/Overseerr is holding it/)).toBeInTheDocument();
    expect(screen.getByText(/Approve it there/)).toBeInTheDocument();
  });

  it("names Overseerr, never the Arrs, everywhere on that route", async () => {
    // Found by looking at the running app, not by reading the diff: ten review rounds and an
    // architecture review all missed four strings on this page — the header, the bulk button, the
    // "already in {app}" line and the sent-section heading — because a diff shows what changed and
    // this page's Arr names had not. The assertion is deliberately the whole page, not four
    // separate lookups, so a fifth string cannot be added without it failing.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
      }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: { "1": "downloaded" },
      radarr: "off",
      sonarr: "off",
      overseerr: "ok",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.target": "overseerr",
      "requests.overseerr.url": "http://overseerr.test",
    });
    renderPage();

    // BOTH tabs. The first version of this checked only the default one and passed against a
    // deliberately re-broken "Sent to Radarr & Sonarr" heading, because that heading lives on the
    // Sent tab — an absence assertion is worthless over a region the test never renders.
    expect(await screen.findByText("Dune")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Radarr|Sonarr/);
    expect(document.body.textContent).toMatch(/Overseerr/);

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    expect(await screen.findByText("Shogun")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Radarr|Sonarr/);
    expect(document.body.textContent).toMatch(/Sent to Overseerr/);
  });

  it("still names the Arrs on the default route", async () => {
    // The control. Switching the route back must restore every one of those strings.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", status: "sent" }),
    ]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "ok",
      overseerr: "off",
    });
    getSettings.mockResolvedValue({
      "requests.enabled": true,
      "requests.radarr.url": "http://radarr.test",
    });
    renderPage();

    expect(await screen.findByText("Dune")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Radarr/);
    expect(document.body.textContent).not.toMatch(/Overseerr/);

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    expect(await screen.findByText("Shogun")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Sent to Radarr/);
    expect(document.body.textContent).not.toMatch(/Overseerr/);
  });

  it("blames Overseerr, not Radarr, when that is the route", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show" }),
    ]);
    // On this route both Arr fields are always "off" — one app answers for films and shows alike.
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "off",
      sonarr: "off",
      overseerr: "unreachable",
    });
    renderPage();

    expect((await screen.findAllByText(/Can.t reach Overseerr/i)).length).toBe(
      2,
    );
    expect(screen.queryByText(/Can.t reach Radarr/i)).toBeNull();
  });

  it("treats a response with no overseerr field as the Arr route", async () => {
    // The field is absent from any response predating it. Reading "is Overseerr in use?" as
    // `!== "off"` made `undefined` mean YES, which sent every existing install down the Overseerr
    // branch and blanked its badges — caught by the two Arr tests above, pinned here on purpose.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "unreachable",
      sonarr: "ok",
    });
    renderPage();

    expect(await screen.findByText(/Can.t reach Radarr/i)).toBeInTheDocument();
    expect(screen.queryByText(/Can.t reach Overseerr/i)).toBeNull();
  });

  it("re-asks the Arrs the moment something is sent to them", async () => {
    // Nothing invalidated this key at all, so a title you had just sent carried no badge until the
    // next poll — or, before there was a poll, until you reloaded the page.
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    getArrStatus.mockResolvedValue({
      statuses: {},
      radarr: "ok",
      sonarr: "off",
    });
    renderPage();

    await screen.findByText("Dune");
    await waitFor(() => expect(getArrStatus).toHaveBeenCalled());
    const before = getArrStatus.mock.calls.length;

    await userEvent.click(screen.getByRole("checkbox", { name: /Dune/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 1$/ }));

    await waitFor(() =>
      expect(getArrStatus.mock.calls.length).toBeGreaterThan(before),
    );
  });

  describe("the language chip", () => {
    async function renderWith(languageMode: string, language: string) {
      getSettings.mockResolvedValue({
        "requests.enabled": true,
        "requests.language_mode": languageMode,
        "requests.preferred_languages": ["en"],
      });
      listRequests.mockResolvedValue([
        candidate({ title: "Kaiju no Kodomo", language }),
      ]);
      renderPage();
      await screen.findByText("Kaiju no Kodomo");
    }

    // Asserted on the ELEMENT, not on a string. `languageName("")` returns "", so querying for the
    // text "Unknown" would pass even with the guard deleted — the badge would just render empty.
    const chips = () => screen.queryAllByTestId("language-chip");

    it("draws no chip on the default 'any' server", async () => {
      // The chip's job is to explain why a title is being HELD BACK. On "any" nothing is, so a chip
      // on every foreign tile would be pure noise on the shipped default.
      await renderWith("any", "ja");
      expect(chips()).toHaveLength(0);
    });

    it("draws a chip for a non-preferred language once a mode is on", async () => {
      await renderWith("prefer", "ja");
      expect(chips()).toHaveLength(1);
      expect(chips()[0]).toHaveTextContent("Japanese");
    });

    it("draws no chip for a preferred language", async () => {
      // An "English" chip on every tile of a mostly-English inbox is the noise this avoids.
      await renderWith("prefer", "en");
      expect(chips()).toHaveLength(0);
    });

    it("draws no chip when the language is unknown", async () => {
      // "" is a title queued before the column existed, or one only a non-TMDB source surfaced.
      // The empty-badge case: a string assertion here cannot tell "no chip" from "blank chip".
      await renderWith("prefer", "");
      expect(chips()).toHaveLength(0);
    });
  });
});

describe("RequestsPage — filters that drop themselves", () => {
  // A picked language or person, or the Rejected tab, is dropped once nothing is left behind it. While
  // another filter is set the same absence can be that filter's doing, so the pick has to stay.
  beforeEach(() => {
    listRequests.mockReset();
    restoreRequests.mockClear();
    getSettings.mockResolvedValue({ "requests.enabled": true });
    getUsers.mockResolvedValue([]);
    getArrStatus.mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off" });
  });

  const pickLanguage = async (name: string) => {
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), name);
  };

  it("drops a picked language once no title on the tab is in it", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Parasite", language: "ko" }),
      candidate({ id: 2, tmdb_id: 2, title: "Dune", language: "en" }),
    ]);
    renderPage();
    await screen.findByText("Parasite");
    await pickLanguage("Korean");
    expect(screen.queryByText("Dune")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Parasite", language: "ko", status: "sent" }),
      candidate({ id: 2, tmdb_id: 2, title: "Dune", language: "en" }),
    ]);
    await userEvent.click(screen.getByRole("checkbox", { name: /Parasite/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));

    expect(await screen.findByText("Dune")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();
  });

  it("keeps a picked language that another filter is hiding, so its chip can still be removed", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Parasite", language: "ko", rating: 7.0 }),
      candidate({ id: 2, tmdb_id: 2, title: "Dune", language: "en", rating: 8.3 }),
    ]);
    renderPage();
    await screen.findByText("Parasite");
    await pickLanguage("Korean");

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    // No Korean title clears 8+, so the language is missing from the menu, yet the pick stays.
    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove the Korean language filter" })).toBeTruthy();
  });

  it("keeps a picked person that another filter is hiding", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Sarah Pick", wanters: ["Sarah"], rating: 5.0 }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"], rating: 8.5 }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    await openFilters();

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();

    // Sarah is still picked: lifting the rating floor brings back her title alone.
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "Any");
    expect(await screen.findByText("Sarah Pick")).toBeTruthy();
    expect(screen.queryByText("Mike Pick")).toBeNull();
    expect(screen.getByRole("button", { name: "Stop filtering by Sarah" })).toBeTruthy();
  });

  it("returns to Waiting when the last rejected title is allowed again", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending" }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "rejected" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Rejected (1)" }));
    expect(screen.queryByText("Dune")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending" }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "pending" }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /Allow again/i }));

    expect(await screen.findByText("Dune")).toBeTruthy();
    expect(screen.queryByRole("tab", { name: /^Rejected/ })).toBeNull();
  });

  it("stays on Rejected when a filter, not an empty tab, hides the rejected titles", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", status: "pending", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 2, title: "Blocked Show", status: "rejected", rating: 5.0 }),
      candidate({ id: 3, tmdb_id: 3, title: "Blocked Too", status: "rejected", rating: 5.5 }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Rejected (2)" }));
    await openFilters();

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    await waitFor(() => expect(screen.queryByText("Blocked Show")).toBeNull());
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.getByRole("tab", { name: /^Rejected/ }).getAttribute("aria-selected")).toBe("true");
  });
});
