import { candidate, renderPage, openFilters, toolbar, rowActions, listRequests, deleteRequests, getSettings, getUsers, getArrStatus } from "@/test/requests-page-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

/**
 * The Arr badge. Three of its four states used to render as the same nothing: a lookup still in
 * flight, an app that never answered, and a title genuinely absent from both. The query also
 * fetched ONCE with no polling and nothing ever invalidated it, so two of those three were states
 * you could sit in indefinitely with no way to tell which you were in.
 */
describe("RequestsPage — the header", () => {
  // Six stacked rows sat above the first title: two sets of buttons, three dropdowns, a person search,
  // a paragraph repeating the page subtitle, and a second paragraph explaining Delete and Reject.
  beforeEach(() => {
    listRequests.mockReset();
    getSettings.mockResolvedValue({ "requests.enabled": true });
    getUsers.mockResolvedValue([]);
    getArrStatus.mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off" });
  });

  const twoWaitingOneSent = () =>
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Acclaimed", rating: 9.1, wanters: ["sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Middling", rating: 5.2, wanters: ["mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Sent One", status: "sent", wanters: ["ann"] }),
    ]);

  it("shows Waiting and Sent as tabs, since they are two lists rather than two filters", async () => {
    twoWaitingOneSent();
    renderPage();

    const tabs = await screen.findByRole("tablist", { name: "Which requests to show" });
    const waiting = within(tabs).getByRole("tab", { name: "Waiting (2)" });
    expect(waiting).toHaveAttribute("aria-selected", "true");
    await userEvent.click(within(tabs).getByRole("tab", { name: "Sent (1)" }));
    expect(within(tabs).getByRole("tab", { name: "Sent (1)" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("Sent One")).toBeTruthy();
  });

  it("finds a title by typing its name in the search", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "accl");

    // The search goes to the server once typing pauses.
    await waitFor(() => expect(screen.queryByText("Middling")).toBeNull());
    expect(screen.getByText("Acclaimed")).toBeTruthy();
  });

  it("finds titles by who wanted them in the same search", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "mike");

    await waitFor(() => expect(screen.queryByText("Acclaimed")).toBeNull());
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("keeps rating and votes behind one Filters button, and shows an active floor as a removable chip", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");
    expect(screen.queryByLabelText("Rating")).toBeNull();

    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");
    expect(screen.queryByText("Middling")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Remove the Rating 8+ filter" }));
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("shows the typed search as a chip, so it can be cleared once nothing matches it", async () => {
    // Search "dune", send Dune, and Arrival is the only title left: the text still filters, and the chip
    // is what takes it off.
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 200, title: "Arrival" }),
    ]);
    renderPage();
    await screen.findByText("Arrival");
    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "dune");
    expect(await screen.findByText("“dune”")).toBeTruthy();

    listRequests.mockResolvedValue([candidate({ id: 2, tmdb_id: 200, title: "Arrival" })]);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Dune" }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));

    // Nothing matches "dune" any more, and the chip is still there to take the search off.
    expect(await screen.findByText(/No waiting title clears these filters/i)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear the search" }));
    expect(await screen.findByText("Arrival")).toBeTruthy();
  });

  it("says what Reject and Dismiss do in the menu where each title is decided", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");
    expect(rowActions("Acclaimed").getByText(/never suggest it again/)).toBeTruthy();
    expect(rowActions("Acclaimed").getByText(/may come back/)).toBeTruthy();
  });

  it("moves between tabs with the arrow keys, and labels the panel by its tab", async () => {
    twoWaitingOneSent();
    renderPage();
    const waiting = await screen.findByRole("tab", { name: "Waiting (2)" });
    expect(waiting).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Sent (1)" })).toHaveAttribute("tabindex", "-1");

    waiting.focus();
    await userEvent.keyboard("{ArrowRight}");

    const sentTab = screen.getByRole("tab", { name: "Sent (1)" });
    expect(sentTab).toHaveAttribute("aria-selected", "true");
    expect(sentTab).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Sent (1)" })).toBeTruthy();
  });

  it("does not repeat the page subtitle above the list", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    expect(screen.queryByText(/Titles Shortlist wanted for your people/)).toBeNull();
  });

  it("turns the select-all row into an action bar that can clear the selection", async () => {
    twoWaitingOneSent();
    renderPage();
    await screen.findByText("Middling");

    await userEvent.click(screen.getByRole("checkbox", { name: "Select Acclaimed" }));

    expect(screen.getByText("1 selected")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.getByText("2 waiting")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Clear selection" })).toBeNull();
  });
});

describe("RequestsPage — the language filter", () => {
  // The approved design put rating, votes AND language in the one Filters menu; only the first two
  // shipped. A title's `language` is TMDB's original language, "" when none was recorded.
  beforeEach(() => {
    listRequests.mockReset();
    deleteRequests.mockClear();
    getSettings.mockResolvedValue({ "requests.enabled": true });
    getUsers.mockResolvedValue([]);
    getArrStatus.mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off" });
  });

  const mixedLanguages = () =>
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Parasite", language: "ko", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 200, title: "Amélie", language: "fr", rating: 7.9 }),
      candidate({ id: 3, tmdb_id: 300, title: "Dune", language: "en", rating: 8.3 }),
      candidate({ id: 4, tmdb_id: 400, title: "Legacy Title", language: "", rating: 7.0 }),
      candidate({ id: 5, tmdb_id: 500, title: "Shogun", language: "ja", status: "sent" }),
      candidate({ id: 6, tmdb_id: 600, title: "Oldboy", language: "ko", status: "sent" }),
    ]);

  const pickLanguage = async (name: string) => {
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), name);
  };

  it("offers the languages on this tab by name, with Any first and Unknown last", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await openFilters();

    const select = screen.getByLabelText("Language");
    // Japanese is only on the Sent tab, so offering it here could only empty the list.
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Any",
      "English",
      "French",
      "Korean",
      "Unknown",
    ]);
    expect(select).toHaveDisplayValue("Any");
  });

  it("shows only titles in the picked language, counted on the Filters button and removable as a chip", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("Korean");

    expect(screen.getByText("Parasite")).toBeTruthy();
    expect(screen.queryByText("Amélie")).toBeNull();
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.queryByText("Legacy Title")).toBeNull();
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");

    await userEvent.selectOptions(screen.getByLabelText("Rating"), "7+");
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("2");

    await userEvent.click(screen.getByRole("button", { name: "Remove the Korean language filter" }));
    expect(screen.getByText("Amélie")).toBeTruthy();
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
    expect(screen.getByRole("button", { name: /^Filters/ })).toHaveTextContent("1");
  });

  it("hides a title of unknown language once a language is picked, and finds it under Unknown", async () => {
    // A title with no recorded language cannot be said to be in English, so picking English hides it
    // — and Unknown is offered so that no title on the tab is unreachable through the menu.
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("English");
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.queryByText("Legacy Title")).toBeNull();

    await pickLanguage("Unknown");
    expect(screen.getByText("Legacy Title")).toBeTruthy();
    expect(screen.queryByText("Dune")).toBeNull();
    expect(screen.getByRole("button", { name: "Remove the unknown language filter" })).toBeTruthy();
  });

  it("is dropped by Clear filters and by a tab change, like the rating and vote floors", async () => {
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");

    await pickLanguage("Korean");
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByText("Dune")).toBeTruthy();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();

    await pickLanguage("Korean");
    // The tab badges follow the filters, so only Oldboy is Korean.
    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));
    // Shogun is Japanese: a Korean filter carried across would hide it.
    expect(await screen.findByText("Shogun")).toBeTruthy();
    expect(screen.getByText("Oldboy")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();
  });

  it("narrows the Sent tab by the languages on that tab", async () => {
    mixedLanguages();
    renderPage("/requests?tab=sent");
    await screen.findByText("Shogun");

    await openFilters();
    expect(
      within(screen.getByLabelText("Language")).getAllByRole("option").map((o) => o.textContent),
    ).toEqual(["Any", "Japanese", "Korean"]);
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Japanese");

    expect(screen.getByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Oldboy")).toBeNull();
  });

  it("says the filters emptied the list and names the control that brings the titles back", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Parasite", language: "ko", rating: 7.5 }),
      candidate({ id: 2, tmdb_id: 200, title: "Dune", language: "en", rating: 8.5 }),
    ]);
    renderPage();
    await screen.findByText("Parasite");

    // Each leaves a title on its own; together they leave none.
    await pickLanguage("Korean");
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");

    expect(screen.getByText(/No waiting title clears these filters/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove the Korean language filter" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByText("Parasite")).toBeTruthy();
    expect(screen.getByText("Dune")).toBeTruthy();
  });

  it("offers no language choice when every title on the tab is in the same language", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Dune", language: "en" }),
      candidate({ id: 2, tmdb_id: 200, title: "Arrival", language: "en" }),
    ]);
    renderPage();
    await screen.findByText("Dune");

    await openFilters();

    // Picking the only language there is would hide nothing.
    expect(screen.getByLabelText("Rating")).toBeTruthy();
    expect(screen.queryByLabelText("Language")).toBeNull();
  });

  it("drops the language once nothing on the tab is in it", async () => {
    // Parasite is the only Korean title waiting. Once it goes, filtering on Korean would empty the
    // queue for a reason the menu no longer offers — the list falls back to every language.
    mixedLanguages();
    renderPage();
    await screen.findByText("Parasite");
    await pickLanguage("Korean");
    expect(screen.queryByText("Dune")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Amélie", language: "fr", rating: 7.9 }),
      candidate({ id: 3, tmdb_id: 300, title: "Dune", language: "en", rating: 8.3 }),
      candidate({ id: 4, tmdb_id: 400, title: "Legacy Title", language: "", rating: 7.0 }),
    ]);
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Parasite" }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));

    await waitFor(() => expect(screen.getByText("Dune")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Remove the Korean language filter" })).toBeNull();
    expect(screen.getByLabelText("Language")).toHaveDisplayValue("Any");
  });
});
