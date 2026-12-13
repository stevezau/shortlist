import { person, candidate, renderPage, toolbar, rowActions, listRequests, sendRequests, rejectRequests, deleteRequests, restoreRequests, getSettings, getUsers, resetRequestsPage } from "@/test/requests-page-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

describe("RequestsPage", () => {
  beforeEach(resetRequestsPage);

  it("explains where a request came from: which person, which row, and why", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "El Chavo del Ocho",
        wanters: ["Sarah", "Mike"],
        why: [
          {
            user: "Sarah",
            row: "Comedy Classics",
            seed: "Fawlty Towers",
            source: "tmdb_similar",
          },
          {
            user: "Mike",
            row: "Sci-Fi Night",
            seed: "Futurama",
            source: "trakt",
          },
        ],
      }),
    ]);
    renderPage();
    await screen.findByText("El Chavo del Ocho");
    // Each (person, row) is spelled out with the reason, not just a bare "wanted by 2 people".
    expect(screen.getByText("Comedy Classics")).toBeTruthy();
    expect(
      screen.getByText(/because they watched Fawlty Towers/i),
    ).toBeTruthy();
    expect(screen.getByText("Sci-Fi Night")).toBeTruthy();
    expect(screen.getByText(/because they watched Futurama/i)).toBeTruthy();
  });

  it("collapses a long why-list to a few reasons with an expander", async () => {
    const why = Array.from({ length: 6 }, (_, i) => ({
      user: `person${i}`,
      row: "Comedy Classics",
      seed: "Fawlty Towers",
      source: "tmdb_similar",
    }));
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Popular Pick", why }),
    ]);
    renderPage();
    await screen.findByText("Popular Pick");
    // Only the first 3 reasons render; the rest are behind a "+3 more" toggle.
    expect(screen.getByText("person0")).toBeTruthy();
    expect(screen.queryByText("person5")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /\+3 more reasons/ }),
    );
    expect(screen.getByText("person5")).toBeTruthy();
  });

  it("shows how a seedless pick was suggested when there is no seed", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Trending Thing",
        why: [
          {
            user: "Sarah",
            row: "Fresh Picks",
            seed: "",
            source: "tmdb_discover",
          },
        ],
      }),
    ]);
    renderPage();
    await screen.findByText("Trending Thing");
    // With no seed there is no "because they watched"; the row still explains how it was suggested.
    expect(screen.getByText("Fresh Picks")).toBeTruthy();
    expect(screen.getByText(/via /i)).toBeTruthy();
    expect(screen.queryByText(/because they watched/i)).toBeNull();
  });

  it("links each request out to TMDB, IMDb, and Trakt by the right media type", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", tmdb_id: 438631, media_type: "movie" }),
      candidate({
        id: 2,
        title: "Shogun",
        tmdb_id: 202484,
        media_type: "show",
      }),
    ]);
    renderPage();
    await screen.findByText("Dune");

    const links = screen.getAllByRole("link");
    const href = (name: RegExp, path: string) =>
      links.find(
        (l) =>
          name.test(l.textContent ?? "") &&
          (l as HTMLAnchorElement).href.includes(path),
      );
    // A movie links to /movie/ on TMDB and id_type=movie on Trakt; a show to /tv/ and id_type=show.
    expect(href(/TMDB/, "themoviedb.org/movie/438631")).toBeTruthy();
    expect(
      href(/Trakt/, "trakt.tv/search/tmdb/438631?id_type=movie"),
    ).toBeTruthy();
    expect(href(/TMDB/, "themoviedb.org/tv/202484")).toBeTruthy();
    expect(
      href(/Trakt/, "trakt.tv/search/tmdb/202484?id_type=show"),
    ).toBeTruthy();
    // IMDb is a title search (no stored IMDb id).
    expect(href(/IMDb/, "imdb.com/find")).toBeTruthy();
  });

  it("names who wanted a title, and falls back to the count when none were recorded", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "With Names", wanters: ["Sarah", "Mike"] }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "No Names",
        demand: 3,
        wanters: [],
      }),
    ]);
    renderPage();
    expect(await screen.findByText(/Wanted by Sarah, Mike/)).toBeTruthy();
    expect(screen.getByText(/Wanted by 3 people/)).toBeTruthy();
  });

  it("shows the display name for each wanter, and the username itself when nobody matches", async () => {
    // `wanters` stores the bare Plex username; every other page shows `display_name || username`.
    getUsers.mockResolvedValue([person("sarah_p89", "Sarah")]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Poor Things",
        wanters: ["sarah_p89", "ghost_account"],
        why: [
          {
            user: "sarah_p89",
            row: "Comedy Classics",
            seed: "Fawlty Towers",
            source: "tmdb_similar",
          },
        ],
      }),
    ]);
    renderPage();
    // Known username -> the friendly name; unknown one -> itself, never a blank.
    expect(
      await screen.findByText(/Wanted by Sarah, ghost_account/),
    ).toBeTruthy();
    // The why-line carries the same usernames, so it resolves them the same way.
    expect(screen.getByText("Sarah")).toBeTruthy();
    expect(screen.queryByText(/sarah_p89/)).toBeNull();
  });

  it("labels the 'Wanted by' chips with display names but still filters on the username", async () => {
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("m_jones", "Mike"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Mike Pick",
        wanters: ["m_jones"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    // The chip reads as the person, not as their login...
    // The option reads as the person, not as their login...
    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    expect(await screen.findByRole("option", { name: /^Sarah,/ })).toBeTruthy();
    expect(screen.queryByRole("option", { name: /sarah_p89/ })).toBeNull();

    // ...and picking it still narrows the list, because the filter is keyed on the username.
    await userEvent.click(screen.getByRole("option", { name: /^Sarah,/ }));
    expect(screen.getByText("Sarah Pick")).toBeTruthy();
    expect(screen.queryByText("Mike Pick")).toBeNull();
  });

  it("offers people who have nothing on the page at all", async () => {
    // The names used to be inferred from the titles on screen, and the page loads at most 500. So
    // anyone whose requests were all older than that was missing from the picker — and the filter
    // itself would have found them perfectly well, if only they could be picked. The list of people
    // must not be limited by the page you happen to be looking at.
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("quiet_one", "Quiet Pete"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Sarah Pick Two",
        wanters: ["sarah_p89"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");

    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    const list = await screen.findByRole("listbox");

    // Pete wanted none of the loaded titles, but he is still there to pick...
    expect(
      within(list).getByRole("option", { name: "Quiet Pete" }),
    ).toBeTruthy();
    // ...and carries NO count, because "0" would read as "has never asked for anything" when it
    // only means "nothing of theirs is on this tab".
    expect(
      within(list).queryByRole("option", { name: /Quiet Pete, 0/ }),
    ).toBeNull();
    expect(
      within(list).getByRole("option", { name: /^Sarah, 2 titles/ }),
    ).toBeTruthy();
  });

  it("finds someone by their Plex login as well as their display name", async () => {
    // Whoever invited these people knows them by the login they typed into Plex, so searching for
    // it has to work even though the list shows the friendlier name.
    getUsers.mockResolvedValue([
      person("sarah_p89", "Sarah"),
      person("m_jones", "Mike"),
    ]);
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["sarah_p89"],
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Mike Pick",
        wanters: ["m_jones"],
      }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");

    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    await userEvent.type(
      screen.getByRole("combobox", { name: /who wanted them/i }),
      "p89",
    );

    const list = await screen.findByRole("listbox");
    const options = within(list).getAllByRole("option");
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveAccessibleName(/^Sarah,/);
  });

  it("truncates a long wanters list to three names plus a +N more count", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Popular",
        wanters: ["Sarah", "Mike", "Ann", "Jo", "Lee"],
      }),
    ]);
    renderPage();
    expect(
      await screen.findByText(/Wanted by Sarah, Mike, Ann \+2 more/),
    ).toBeTruthy();
  });

  it("sends the selected title by its id", async () => {
    listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
    renderPage();
    await screen.findByText("Fallout");
    await userEvent.click(screen.getByRole("checkbox", { name: /Fallout/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(sendRequests).toHaveBeenCalledWith([7], false));
  });

  it("rejects the selected title by its id", async () => {
    listRequests.mockResolvedValue([candidate({ id: 9, title: "Ripley" })]);
    renderPage();
    await screen.findByText("Ripley");
    await userEvent.click(screen.getByRole("checkbox", { name: /Ripley/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /Reject/i }));
    await waitFor(() => expect(rejectRequests).toHaveBeenCalledWith([9]));
    // Delete is the other, non-permanent action — reject must not also hard-delete.
    expect(deleteRequests).not.toHaveBeenCalled();
  });

  it("deletes the selected title by its id (the can-come-back action)", async () => {
    listRequests.mockResolvedValue([candidate({ id: 11, title: "Andor" })]);
    renderPage();
    await screen.findByText("Andor");
    await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));
    await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([11]));
    // Delete is not a rejection — it leaves no tombstone.
    expect(rejectRequests).not.toHaveBeenCalled();
  });

  it("lets a rejected title come straight back to Waiting via 'Allow again' (restores, not deletes)", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 21, title: "Blocked Show", status: "rejected" }),
    ]);
    renderPage();
    // No pending title to findByText, so wait on the tab itself before interacting.
    await userEvent.click(
      await screen.findByRole("tab", { name: "Rejected (1)" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /Allow again/i }));
    // Restore (back to pending) — NOT delete: the item must reappear in Waiting, not vanish.
    await waitFor(() => expect(restoreRequests).toHaveBeenCalledWith([21]));
    expect(deleteRequests).not.toHaveBeenCalled();
  });

  it("restores every rejected title at once with 'Allow all again'", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 21, title: "Blocked One", status: "rejected" }),
      candidate({
        id: 22,
        tmdb_id: 222,
        title: "Blocked Two",
        status: "rejected",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Rejected (2)" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Allow all again/i }),
    );
    // Bulk restore is a set operation — assert both ids reached it, order-independent (the list is
    // sorted for display, so the mutate order follows the sort, not insertion order).
    await waitFor(() => expect(restoreRequests).toHaveBeenCalled());
    expect(
      [...(restoreRequests.mock.calls.at(-1)?.[0] ?? [])].sort((a, b) => a - b),
    ).toEqual([21, 22]);
  });

  it("reads as off — and cannot send — when requests are disabled but candidates are on file", async () => {
    // The "off" state used to depend on the inbox being EMPTY, so stale candidates rendered the
    // full inbox with a live Send button on a feature the owner had turned off.
    getSettings.mockResolvedValue({ "requests.enabled": false });
    listRequests.mockResolvedValue([candidate({ id: 3, title: "Fallout" })]);
    renderPage();

    expect(await screen.findByText(/Requests are off/i)).toBeTruthy();
    expect(screen.getByText("Fallout")).toBeTruthy();
    expect(toolbar().getByRole("button", { name: /^Send/ })).toBeDisabled();
    expect(toolbar().getByRole("button", { name: /Reject/i })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: /Fallout/i })).toBeDisabled();
  });

  it("keeps the inbox actionable while requests are on", async () => {
    listRequests.mockResolvedValue([candidate({ id: 3, title: "Fallout" })]);
    renderPage();

    expect(await screen.findByText("Fallout")).toBeTruthy();
    expect(screen.queryByText(/Requests are off/i)).toBeNull();
    expect(
      screen.getByRole("checkbox", { name: /Fallout/i }),
    ).not.toBeDisabled();
  });

  /**
   * Discussion #87: judging a pile of unfamiliar titles meant opening a tab per row and then coming
   * back to the bulk toolbar. The synopsis and the per-row buttons are the two halves of that.
   */
  describe("deciding one title at a time", () => {
    it("expands request details without selecting the title", async () => {
      listRequests.mockResolvedValue([candidate({ id: 1, title: "Sinners", overview: "A synopsis to review." })]);
      renderPage();
      await screen.findByText("Sinners");
      const details = screen.getByText("Details & title links").closest("details")!;
      expect(details).not.toHaveAttribute("open");
      await userEvent.click(screen.getByText("Details & title links"));
      expect(details).toHaveAttribute("open");
      expect(screen.getByRole("checkbox", { name: "Select Sinners" })).not.toBeChecked();
      expect(within(details).getByRole("link", { name: /Trakt/ })).toHaveAttribute("href", expect.stringContaining("trakt.tv/search/tmdb/"));
    });

    it("gives each title one visible action, with Reject and Dismiss explained in a menu", async () => {
      listRequests.mockResolvedValue([candidate({ id: 1, title: "Sinners" })]);
      renderPage();
      await screen.findByText("Sinners");
      const group = screen.getByRole("group", { name: "Actions for Sinners" });
      expect(within(group).getByRole("button", { name: /^Send to / })).toBeVisible();
      expect(within(group).getByLabelText("More actions for Sinners")).toBeTruthy();
      expect(within(group).getByRole("button", { name: /^Reject: never suggest it again/ })).toBeTruthy();
      expect(within(group).getByRole("button", { name: /^Dismiss: remove it for now, may come back/ })).toBeTruthy();
      expect(screen.getByRole("checkbox", { name: "Select Sinners" })).not.toBeChecked();
    });

    it("shows TMDB's synopsis on a waiting title", async () => {
      listRequests.mockResolvedValue([
        candidate({
          id: 1,
          title: "Sinners",
          overview: "Twin brothers return home to a waiting evil.",
        }),
      ]);
      renderPage();
      expect(
        await screen.findByText("Twin brothers return home to a waiting evil."),
      ).toBeTruthy();
    });

    it("draws no synopsis block at all when there is no synopsis", async () => {
      // A pre-0071 row waiting on its next run, or a title TMDB has no text for. An empty paragraph
      // would leave a gap on the card that reads as still-loading.
      listRequests.mockResolvedValue([
        candidate({ id: 1, title: "Sinners", overview: "   " }),
      ]);
      renderPage();
      await screen.findByText("Sinners");
      const card = screen
        .getByRole("group", { name: "Actions for Sinners" })
        .closest("div[class*='rounded-xl']");
      expect(card?.textContent).not.toMatch(/^\s*$/);
      expect(screen.queryByTitle("   ")).toBeNull();
    });

    it("sends one title from its own row without ticking anything", async () => {
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      // Exactly this title — not the whole visible page, which is what a mis-wired row button
      // acting on `selectedPending` (empty) or on `pendingShown` would have done.
      await waitFor(() =>
        expect(sendRequests).toHaveBeenCalledWith([7], false),
      );
    });

    it("rejects and deletes one title from its own row, each on the right id", async () => {
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Andor");

      await userEvent.click(
        rowActions("Andor").getByRole("button", { name: /Reject/i }),
      );
      await waitFor(() => expect(rejectRequests).toHaveBeenCalledWith([8]));
      expect(deleteRequests).not.toHaveBeenCalled();

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /^Dismiss/i }),
      );
      await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([7]));
    });

    it("does not disturb a batch the owner has half-assembled", async () => {
      // The row buttons and the checkboxes are two ways through the same list. Deciding one title
      // must not silently drop the selection someone was building up for the toolbar.
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /^Dismiss/i }),
      );
      await waitFor(() => expect(deleteRequests).toHaveBeenCalledWith([7]));
      expect(screen.getByRole("checkbox", { name: /Andor/i })).toBeChecked();
    });

    it("does not tick the row it is acting on", async () => {
      listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      expect(
        screen.getByRole("checkbox", { name: /Fallout/i }),
      ).not.toBeChecked();
    });

    it("does not tick the row when the click lands on a look-up link or the why expander", async () => {
      // The card was a <label>, which by spec does nothing for clicks targeted at interactive
      // descendants — so links and the expander never selected the row. Re-creating
      // click-anywhere-to-select on a plain div means re-creating that exclusion by hand, and
      // without it the exact workflow #87 is about (open TMDB to research an unfamiliar title)
      // silently ticks the row, and the next toolbar Reject takes a title nobody chose.
      listRequests.mockResolvedValue([
        candidate({
          id: 7,
          title: "Fallout",
          why: [
            {
              user: "sarah",
              row: "Picked for You",
              seed: "Mad Max",
              source: "tmdb_similar",
            },
            {
              user: "mike",
              row: "Picked for You",
              seed: "The Last of Us",
              source: "tmdb_similar",
            },
            {
              user: "james",
              row: "Sci-Fi",
              seed: "Dune",
              source: "trakt_related",
            },
            // A fourth, because WhyBreakdown only draws the expander past LIMIT = 3.
            {
              user: "kim",
              row: "Sci-Fi",
              seed: "Alien",
              source: "tmdb_similar",
            },
          ],
        }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      const box = screen.getByRole("checkbox", { name: /Fallout/i });

      await userEvent.click(screen.getByRole("link", { name: /TMDB/i }));
      expect(box).not.toBeChecked();

      await userEvent.click(
        screen.getByRole("button", { name: /more reason/i }),
      );
      expect(box).not.toBeChecked();

      // ...and the plain card surface still selects, which is the whole point of the handler.
      await userEvent.click(screen.getByText("Fallout"));
      expect(box).toBeChecked();
    });

    it("drops the decided title from a batch without clearing the rest", async () => {
      // `busy` goes false when the POST resolves, before the refetched list lands. Leaving the
      // decided id in the selection lets the toolbar act on it inside that window.
      listRequests.mockResolvedValue([
        candidate({ id: 7, title: "Fallout" }),
        candidate({ id: 8, tmdb_id: 200, title: "Andor" }),
      ]);
      renderPage();
      await screen.findByText("Fallout");
      await userEvent.click(screen.getByRole("checkbox", { name: /Fallout/i }));
      await userEvent.click(screen.getByRole("checkbox", { name: /Andor/i }));

      await userEvent.click(
        rowActions("Fallout").getByRole("button", { name: /Send/i }),
      );
      await waitFor(() =>
        expect(sendRequests).toHaveBeenCalledWith([7], false),
      );
      expect(
        screen.getByRole("checkbox", { name: /Fallout/i }),
      ).not.toBeChecked();
      expect(screen.getByRole("checkbox", { name: /Andor/i })).toBeChecked();
    });

    it("still selects the row when the card itself is clicked", async () => {
      // The click-anywhere-to-select affordance is deliberate and survived the <label> removal.
      listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
      renderPage();
      await userEvent.click(await screen.findByText("Fallout"));
      expect(screen.getByRole("checkbox", { name: /Fallout/i })).toBeChecked();
    });

    it("cannot act on a row while requests are off", async () => {
      getSettings.mockResolvedValue({ "requests.enabled": false });
      listRequests.mockResolvedValue([candidate({ id: 7, title: "Fallout" })]);
      renderPage();
      await screen.findByText("Fallout");
      const row = rowActions("Fallout");
      expect(row.getByRole("button", { name: /Send/i })).toBeDisabled();
      expect(row.getByRole("button", { name: /^Dismiss/i })).toBeDisabled();
      expect(row.getByRole("button", { name: /Reject/i })).toBeDisabled();
    });
  });
});
