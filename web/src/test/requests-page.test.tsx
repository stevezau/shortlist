import { candidate, renderPage, pickPerson, openFilters, listRequests, listRequestsPage, clearRequests, requestAgain, getSettings, listAcquisitionClaims, releaseAcquisitionClaim, resetRequestsPage } from "@/test/requests-page-support";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

describe("RequestsPage", () => {
  beforeEach(resetRequestsPage);

  it("lists the sends it could not confirm and allows a retry after destination review", async () => {
    listRequests.mockResolvedValue([]);
    listAcquisitionClaims.mockResolvedValue({
      items: [
        { id: 1, candidate_id: 10, origin: "manual", title: "Unknown send", tmdb_id: 10, media_type: "movie", destination: "Radarr", status: "outcome_unknown", created_at: "2026-10-05T00:00:00+00:00", external_started_at: null, finished_at: null, review_token: "a".repeat(64) },
      ],
      next_offset: null,
    });
    renderPage();
    expect(await screen.findByText("Sends we couldn\u2019t confirm")).toBeTruthy();
    expect(screen.getByText("Check whether each title arrived in Radarr, Sonarr or Overseerr, and allow a retry only if it didn\u2019t.")).toBeTruthy();
    expect(screen.queryByText(/Active claims/)).toBeNull();
    expect(screen.getAllByRole("button", { name: "Allow retry" })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Allow retry" }));
    await waitFor(() => expect(releaseAcquisitionClaim).toHaveBeenCalledWith(1, "a".repeat(64), "outcome_unknown"));
  });

  it("renders nothing when no send is waiting on the owner", async () => {
    listRequests.mockResolvedValue([]);
    listAcquisitionClaims.mockReset();
    listAcquisitionClaims.mockResolvedValue({ items: [], next_offset: null });
    renderPage();
    expect(await screen.findByText(/Nothing waiting/i)).toBeTruthy();
    await waitFor(() => expect(listAcquisitionClaims).toHaveBeenCalled());
    await listAcquisitionClaims.mock.results[0]?.value;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText("Sends we couldn\u2019t confirm")).toBeNull();
  });

  it("shows an empty state when nothing has ever been queued", async () => {
    listRequests.mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/Nothing waiting/i)).toBeTruthy();
  });

  it("says a waiting movie was held by the owner's request filter, and how to send it anyway", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "BTS: Permission to Dance on Stage", detail: "held by your request filter: tag “concert film”" }),
      candidate({ id: 2, title: "A drama", detail: "demand below auto_min_demand (4)" }),
    ]);
    renderPage();
    expect(await screen.findByText("BTS: Permission to Dance on Stage")).toBeTruthy();
    expect(screen.getAllByText(/Held by your request filter \(tag “concert film”\)/)).toHaveLength(1);
    expect(screen.getByText(/Send it yourself if you want it/i)).toBeTruthy();
  });

  it("reads the held reason the current backend writes, with a colon", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Concert", detail: "held by your request filter: tag “concert film”" }),
    ]);
    renderPage();
    expect(await screen.findByText("Concert")).toBeTruthy();
    expect(screen.getAllByText(/Held by your request filter \(tag “concert film”\)/)).toHaveLength(1);
  });

  it("warns when a waiting title is on the arr's exclusion list, naming the right app", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        title: "Amazing Digital Circus",
        media_type: "show",
        excluded: true,
      }),
    ]);
    renderPage();
    expect(await screen.findByText("Amazing Digital Circus")).toBeTruthy();
    expect(
      // "fetch", not "add": Radarr adds, Overseerr fetches, and the sentence is shared.
      screen.getByText(/Sonarr was told never to fetch this again/i),
    ).toBeTruthy();
    // The Arr's own word for it stays, so the owner can find the setting there.
    expect(screen.getByText(/import exclusion/i)).toBeTruthy();
  });

  it("shows a distinct 'off' empty state when requests are disabled", async () => {
    listRequests.mockResolvedValue([]);
    getSettings.mockResolvedValue({ "requests.enabled": false });
    renderPage();
    // Never implies auto-send is running; points the owner at Settings to turn it on.
    expect(await screen.findByText(/Requests are off/i)).toBeTruthy();
    expect(screen.getByText(/Go to Settings . Requests/i)).toBeTruthy();
  });

  it("files a sent title under the Sonarr/Radarr send log with its outcome and when", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        detail: "added to Sonarr",
        updated_at: "2026-07-17T03:31:00Z",
      }),
    ]);
    renderPage();
    // The inbox opens on Waiting; the sent title lives behind the "Sent" tab (labelled with its count).
    expect(await screen.findByText("Dune: Part Two")).toBeTruthy();
    expect(screen.queryByText("Shogun")).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));
    expect(screen.getByText("Shogun")).toBeTruthy();
    // The log is its own section, and each entry carries the app's answer (the outcome).
    expect(
      screen.getByRole("heading", { name: "Sent to Radarr & Sonarr" }),
    ).toBeTruthy();
    expect(screen.getByText(/added to Sonarr/i)).toBeTruthy();
  });

  it("clears a sent title from the send log (hides it, doesn't un-send)", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^Clear$/i }));
    await waitFor(() => expect(clearRequests).toHaveBeenCalledWith([2]));
  });

  it("moves a sent title back to Waiting only after the owner confirms", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show", status: "sent" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (1)" }));

    await userEvent.click(screen.getByRole("button", { name: "Request again" }));
    const dialog = await screen.findByRole("dialog", { name: "Request Shogun again?" });
    expect(requestAgain).not.toHaveBeenCalled();
    expect(within(dialog).getByText(/goes back to Waiting/)).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "Move to Waiting" }));
    await waitFor(() => expect(requestAgain).toHaveBeenCalledWith(2));
  });

  it("does not call the server when the owner cancels Request again", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show", status: "sent" }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("tab", { name: "Sent (1)" }));
    await userEvent.click(screen.getByRole("button", { name: "Request again" }));
    const dialog = await screen.findByRole("dialog", { name: "Request Shogun again?" });

    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(requestAgain).not.toHaveBeenCalled();
  });

  it("deep-links a sent show straight to its Sonarr series page via the captured slug", async () => {
    // Sonarr has no id-based URL, so the direct link needs the titleSlug captured at send time.
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.sonarr.url": "https://sonarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        arr_slug: "shogun",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    const open = screen.getByRole("link", { name: /Open in Sonarr/i });
    expect((open as HTMLAnchorElement).href).toBe(
      "https://sonarr.example.com/series/shogun",
    );
  });

  it("falls back to the Sonarr home for a legacy sent show with no captured slug", async () => {
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.sonarr.url": "https://sonarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        media_type: "show",
        status: "sent",
        arr_slug: null, // sent before slugs were recorded — no dead /series/ link
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    const open = screen.getByRole("link", { name: /Open in Sonarr/i });
    expect((open as HTMLAnchorElement).href).toBe("https://sonarr.example.com/");
  });

  it("deep-links a sent movie to its Radarr page (slug when captured, else TMDB id)", async () => {
    getSettings.mockResolvedValueOnce({
      "requests.enabled": true,
      "requests.radarr.url": "https://radarr.example.com",
    });
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 603,
        title: "The Matrix",
        media_type: "movie",
        status: "sent",
        arr_slug: "the-matrix-603",
      }),
    ]);
    renderPage();
    await userEvent.click(
      await screen.findByRole("tab", { name: "Sent (1)" }),
    );
    const open = screen.getByRole("link", { name: /Open in Radarr/i });
    expect((open as HTMLAnchorElement).href).toBe(
      "https://radarr.example.com/movie/the-matrix-603",
    );
  });

  it("shows the send log on the Sent tab with a findable empty state before the first send", async () => {
    // The Sent tab is always offered so the log is reachable before anything's gone out — it
    // explains itself ("Nothing sent yet") rather than looking broken or missing.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
    ]);
    renderPage();
    await screen.findByText("Dune: Part Two");
    await userEvent.click(screen.getByRole("tab", { name: "Sent" }));
    expect(
      screen.getByRole("heading", { name: "Sent to Radarr & Sonarr" }),
    ).toBeTruthy();
    expect(screen.getByText(/Nothing sent yet/i)).toBeTruthy();
  });

  it("opens straight on the send log when deep-linked with ?tab=sent", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Shogun",
        status: "sent",
        detail: "added to Sonarr",
      }),
    ]);
    renderPage("/requests?tab=sent");
    // The dashboard's "View the full send log" lands here; the sent title is visible without a click.
    expect(await screen.findByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Dune: Part Two")).toBeNull();
  });

  it("opens on the Rejected tab when deep-linked (accepting the legacy ?tab=dismissed alias)", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Old Reject",
        status: "rejected",
      }),
    ]);
    // `?tab=dismissed` is the old name; it must still land on the renamed Rejected tab.
    renderPage("/requests?tab=dismissed");
    expect(await screen.findByText("Old Reject")).toBeTruthy();
    expect(screen.queryByText("Dune: Part Two")).toBeNull();
    expect(screen.getByRole("tab", { name: "Rejected (1)" })).toBeTruthy();
  });

  it("falls back to Waiting when the deep-linked tab has no items to show", async () => {
    // The Rejected tab isn't even offered when nothing's rejected, so a stale `?tab=rejected`
    // link must land on Waiting rather than a blank view — the same guard that self-heals when a
    // selected tab's items age out.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
    ]);
    renderPage("/requests?tab=rejected");
    expect(await screen.findByText("Dune: Part Two")).toBeTruthy();
    expect(screen.queryByRole("tab", { name: /^Rejected/ })).toBeNull();
  });

  it("splits the waiting queue by library (Movies / Shows) when both are present", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Shogun", media_type: "show" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    expect(screen.getByText("Shogun")).toBeTruthy();
    // The media filter appears (with per-type counts) because the queue mixes both.
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by library" }), "movie");
    expect(screen.getByText("Dune")).toBeTruthy();
    expect(screen.queryByText("Shogun")).toBeNull();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Filter by library" }), "show");
    expect(screen.getByText("Shogun")).toBeTruthy();
    expect(screen.queryByText("Dune")).toBeNull();
  });

  it("re-orders the waiting queue by rating when 'Top rated' is chosen", async () => {
    // Default sort is Recent (newest id first), so [Low(id 2), High(id 1)]; 'Top rated' flips it.
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "High Rated", rating: 9.1 }),
      candidate({ id: 2, tmdb_id: 200, title: "Low Rated", rating: 5.2 }),
    ]);
    renderPage();
    await screen.findByText("High Rated");
    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    const high = screen.getByText("High Rated");
    const low = screen.getByText("Low Rated");
    // High is rendered before Low once sorted by rating.
    expect(
      high.compareDocumentPosition(low) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("shows the poster from TMDB's image CDN, and a placeholder when there is none", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Has Art", poster_path: "/abc.jpg" }),
      candidate({ id: 2, tmdb_id: 200, title: "No Art", poster_path: "" }),
    ]);
    renderPage();
    await screen.findByText("Has Art");

    // Built from the stored PATH — the host and size bucket are the UI's call, not the database's.
    const posters = Array.from(document.querySelectorAll("img"));
    expect(posters).toHaveLength(1); // only the title that has artwork
    const [poster] = posters;
    expect(poster?.getAttribute("src")).toBe(
      "https://image.tmdb.org/t/p/w154/abc.jpg",
    );
    // Off-screen posters must not be fetched on load — a 40-title inbox would be megabytes.
    expect(poster?.getAttribute("loading")).toBe("lazy");
    // Decorative: the title sits beside it as real text, so it must not be announced twice.
    expect(poster?.getAttribute("alt")).toBe("");
    // The art-less title still renders (a placeholder tile), rather than vanishing or breaking.
    expect(screen.getByText("No Art")).toBeTruthy();
  });

  it("falls back to the placeholder when the poster fails to load", async () => {
    // TMDB's CDN is a third-party host: a restrictive network or an ad-blocker fails the request
    // long after the path looked valid. That must not leave a broken-image icon in every row.
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Has Art", poster_path: "/abc.jpg" }),
    ]);
    renderPage();
    await screen.findByText("Has Art");

    const poster = document.querySelector("img");
    expect(poster).toBeTruthy();
    fireEvent.error(poster as HTMLImageElement);
    await waitFor(() => expect(document.querySelector("img")).toBeNull());
    expect(screen.getByText("Has Art")).toBeTruthy(); // the row itself survives
  });

  it("says the filters emptied the queue rather than showing a blank list", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Middling", rating: 5.2 }),
      candidate({ id: 2, tmdb_id: 200, title: "Also Middling", rating: 5.4 }),
    ]);
    renderPage();
    await screen.findByText("Middling");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "9+");
    expect(screen.queryByText("Middling")).toBeNull();
    // Not a blank panel: it says how many are waiting and how to get them back.
    expect(
      screen.getByText(/No waiting title clears these filters/i),
    ).toBeTruthy();
    // ...and one click restores them.
    await userEvent.click(
      screen.getByRole("button", { name: "Clear filters" }),
    );
    expect(screen.getByText("Middling")).toBeTruthy();
  });

  it("sends the picked names to the server and counts them from its answer", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "Sarah Pick", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Both Pick", wanters: ["Sarah", "Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");

    await waitFor(() => expect(screen.queryByText("Mike Pick")).toBeNull());
    expect(listRequestsPage).toHaveBeenLastCalledWith(
      expect.objectContaining({ wanted_by: ["Sarah"], status: "pending", offset: 0 }),
    );
    // Her chip is counted by the server over the whole tab.
    expect(screen.getByText("Sarah (2)")).toBeTruthy();
  });

  it("opens on the first hundred titles and moves between pages with Next and Previous", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 230 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${String(i + 1).padStart(3, "0")}` }),
      ),
    );
    renderPage();
    await screen.findByText("1 to 100 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 100, offset: 0 }));
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 200 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 100, offset: 100 }));

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("201 to 230 of 230");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByText("101 to 200 of 230");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 100 }));
  });

  it("goes back to the first page when the page size changes, and remembers the size", async () => {
    localStorage.removeItem("shortlist.requests.page-size");
    listRequests.mockResolvedValue(
      Array.from({ length: 120 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 120");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 120 of 120");

    await userEvent.selectOptions(screen.getByLabelText("Per page"), "25");

    await screen.findByText("1 to 25 of 120");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 25, offset: 0 }));
    expect(localStorage.getItem("shortlist.requests.page-size")).toBe("25");
  });

  it("opens with the page size chosen last time", async () => {
    localStorage.setItem("shortlist.requests.page-size", "10");
    listRequests.mockResolvedValue(
      Array.from({ length: 30 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();

    await screen.findByText("1 to 10 of 30");
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 10 }));
    localStorage.removeItem("shortlist.requests.page-size");
  });

  it("shows no pager while everything fits on the smallest page", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, title: "Dune" })]);
    renderPage();
    await screen.findByText("Dune");

    expect(screen.queryByRole("navigation", { name: "Pages" })).toBeNull();
  });

  it("goes back to the first page when a filter changes", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 150 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}`, language: i % 2 ? "ko" : "en" }),
      ),
    );
    renderPage();
    await screen.findByText("1 to 100 of 150");
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("101 to 150 of 150");

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");

    await screen.findByText("1 to 100 of 150");
    expect(listRequestsPage).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort: "rating", offset: 0 }),
    );
  });

  it("asks for the Sent tab itself, so a long Waiting queue cannot hide it", async () => {
    listRequests.mockResolvedValue([
      ...Array.from({ length: 1539 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Waiting ${i + 1}` })),
      candidate({ id: 5000, tmdb_id: 5000, title: "Already Sent", status: "sent" }),
      candidate({ id: 5001, tmdb_id: 5001, title: "Turned Down", status: "rejected" }),
    ]);
    renderPage();
    await screen.findByRole("tab", { name: "Sent (1)" });
    expect(screen.getByRole("tab", { name: "Waiting (1,539)" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Rejected (1)" })).toBeTruthy();

    await userEvent.click(screen.getByRole("tab", { name: "Sent (1)" }));

    expect(await screen.findByText("Already Sent")).toBeTruthy();
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ status: "sent" }));
  });

});
