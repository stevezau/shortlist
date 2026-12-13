import { candidate, renderPage, pickPerson, openFilters, toolbar, listRequests, listRequestsPage, listRequestIds, sendRequests, rejectRequests, clearRequests, resetRequestsPage } from "@/test/requests-page-support";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

describe("RequestsPage", () => {
  beforeEach(resetRequestsPage);

  it("sends the search and the filters as query parameters", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", language: "en", media_type: "movie", rating: 8.5 }),
      candidate({ id: 2, tmdb_id: 2, title: "Shogun", language: "ja", media_type: "show", rating: 8.9 }),
      candidate({ id: 3, tmdb_id: 3, title: "Akira", language: "ja", media_type: "movie", rating: 8.2 }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "8+");
    await userEvent.selectOptions(screen.getByLabelText("Votes"), "1k+");
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Japanese");
    await userEvent.selectOptions(screen.getByLabelText("Filter by library"), "Shows (1)");
    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "sho");

    await waitFor(() =>
      expect(listRequestsPage).toHaveBeenLastCalledWith(
        expect.objectContaining({
          status: "pending",
          min_rating: 8,
          min_votes: 1000,
          language: "ja",
          media_type: "show",
          q: "sho",
        }),
      ),
    );
  });

  it("asks for titles with no recorded language with an empty language", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune", language: "en" }),
      candidate({ id: 2, tmdb_id: 2, title: "Legacy Title", language: "" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Language"), "Unknown");

    await waitFor(() => expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ language: "" })));
  });

  it("waits for typing to pause before it asks the server", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Dune" }),
      candidate({ id: 2, tmdb_id: 2, title: "Arrival" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    listRequestsPage.mockClear();

    await userEvent.type(screen.getByRole("combobox", { name: /who wanted them/i }), "arri", { delay: 10 });

    await waitFor(() => expect(listRequestsPage).toHaveBeenCalled());
    // One request for the finished word, not one per letter.
    expect(listRequestsPage).toHaveBeenCalledTimes(1);
    expect(listRequestsPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: "arri" }));
  });

  it("selects every title the filters match across pages, then acts on them 1000 ids at a time", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 2300 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 2,300");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2,300 waiting/ }));
    expect(toolbar().getByText("100 selected")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Select all 2,300 waiting titles" }));

    expect(await toolbar().findByText("2,300 selected")).toBeTruthy();
    expect(screen.getByText("All 2,300 waiting titles are selected.")).toBeTruthy();
    expect(listRequestIds).toHaveBeenCalledWith(expect.objectContaining({ status: "pending" }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Reject/ }));

    await waitFor(() => expect(rejectRequests).toHaveBeenCalledTimes(3));
    const sizes = rejectRequests.mock.calls.map(([ids]) => ids.length);
    expect(sizes).toEqual([1000, 1000, 300]);
    const everyId = rejectRequests.mock.calls.flatMap(([ids]) => ids);
    expect(new Set(everyId).size).toBe(2300);
  });

  it("offers to select every page only once the whole page is ticked, and clears the selection on a filter change", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 150 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("1 to 100 of 150");
    expect(screen.queryByRole("button", { name: /^Select all 150/ })).toBeNull();

    await userEvent.click(screen.getByRole("checkbox", { name: /^150 waiting/ }));
    expect(screen.getByRole("button", { name: "Select all 150 waiting titles" })).toBeTruthy();

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    await screen.findByText("1 to 100 of 150");
    expect(screen.queryByRole("group", { name: "Actions for the selected titles" })).toBeTruthy();
    expect(screen.queryByText(/100 selected/)).toBeNull();
  });

  it("asks before sending more than 25 titles, then sends them 25 at a time with progress", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    let release: () => void = () => undefined;
    sendRequests.mockImplementation((ids: number[]) =>
      new Promise((resolve) => {
        release = () => resolve({ sent: ids.length, dry_run: false, outcomes: [] });
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));

    // Nothing is sent until the owner agrees.
    expect(sendRequests).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Send 60 titles?")).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "Send 60" }));

    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));
    expect(sendRequests.mock.calls[0]?.[0]).toHaveLength(25);
    expect(await screen.findByText("0 of 60 done, 0 sent.")).toBeTruthy();
    release();
    expect(await screen.findByText("25 of 60 done, 25 sent.")).toBeTruthy();
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(2));
    release();
    await screen.findByText("50 of 60 done, 50 sent.");
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(3));
    expect(sendRequests.mock.calls[2]?.[0]).toHaveLength(10);
    release();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
    expect(screen.getByText("60 of 60 done, 60 sent.")).toBeTruthy();
    const everyId = sendRequests.mock.calls.flatMap(([ids]) => ids);
    expect(new Set(everyId).size).toBe(60);
    sendRequests.mockImplementation(() => Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }));
  });

  it("stops after the batch in flight when Stop is pressed, leaving the rest waiting", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    let release: () => void = () => undefined;
    sendRequests.mockImplementation((ids: number[]) =>
      new Promise((resolve) => {
        release = () => resolve({ sent: ids.length, dry_run: false, outcomes: [] });
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));
    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));

    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
    release();

    expect(await screen.findByText(/Stopped\. 25 of 60 done, 25 sent\./)).toBeTruthy();
    expect(sendRequests).toHaveBeenCalledTimes(1);
    sendRequests.mockImplementation(() => Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }));
  });

  it("keeps going past a title the server skipped, and counts only the titles sent", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests.mockImplementation((ids: number[]) =>
      Promise.resolve({
        sent: ids.length - 1,
        dry_run: false,
        outcomes: [{ id: ids[0] ?? 0, title: "Held", status: "skipped_claimed", detail: "A previous send is unfinished." }],
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    expect(await screen.findByText("60 of 60 done, 57 sent.")).toBeTruthy();
    expect(sendRequests).toHaveBeenCalledTimes(3);
    sendRequests.mockImplementation(() => Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }));
  });

  it("names each title the server skipped after a batched send, with the reason", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests.mockImplementation((ids: number[]) =>
      Promise.resolve({
        sent: ids.length - 1,
        dry_run: false,
        outcomes: [
          { id: ids[0] ?? 0, title: `Held ${ids[0]}`, status: "skipped_claimed", detail: "A send of this title is still running." },
        ],
      }),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    await screen.findByText("60 of 60 done, 57 sent.");
    expect(screen.getAllByText(/^Skipped Held \d+: A send of this title is still running\.$/)).toHaveLength(3);
    sendRequests.mockImplementation(() => Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }));
  });

  it("names the title the server skipped on a single send, and says nothing when none were skipped", async () => {
    listRequests.mockResolvedValue([candidate({ id: 1, tmdb_id: 1, title: "Title 1" })]);
    sendRequests.mockResolvedValueOnce({
      sent: 0,
      dry_run: false,
      outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
    });
    renderPage();
    await screen.findByText("Title 1");
    expect(screen.queryByText(/^Skipped /)).toBeNull();
    await userEvent.click(screen.getByRole("checkbox", { name: /^1 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send/ }));

    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();
  });

  it("keeps the skipped note of a send still running when the owner changes the list", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Title 1" }),
      candidate({ id: 2, tmdb_id: 2, title: "Title 2" }),
    ]);
    let finish: (value: Awaited<ReturnType<typeof sendRequests>>) => void = () => {};
    sendRequests.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send/ }));

    await userEvent.selectOptions(screen.getByLabelText("Sort"), "Top rated");
    finish({
      sent: 0,
      dry_run: false,
      outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
    });

    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();
  });

  it("drops the skipped note when the owner next acts or changes the tab", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 1, title: "Title 1" }),
      candidate({ id: 2, tmdb_id: 2, title: "Title 2" }),
    ]);
    sendRequests
      .mockResolvedValueOnce({
        sent: 0,
        dry_run: false,
        outcomes: [{ id: 1, title: "Title 1", status: "skipped_claimed", detail: "This title was already sent." }],
      })
      .mockResolvedValueOnce({
        sent: 0,
        dry_run: false,
        outcomes: [{ id: 2, title: "Title 2", status: "skipped_claimed", detail: "This title was already sent." }],
      });
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 2/ }));
    expect(await screen.findByText("Skipped Title 1: This title was already sent.")).toBeTruthy();

    await userEvent.click(screen.getByRole("checkbox", { name: /^2 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 2/ }));

    expect(await screen.findByText("Skipped Title 2: This title was already sent.")).toBeTruthy();
    expect(screen.queryByText("Skipped Title 1: This title was already sent.")).toBeNull();

    await userEvent.click(screen.getByRole("tab", { name: /^Sent/ }));
    await userEvent.click(screen.getByRole("tab", { name: /^Waiting/ }));
    expect(screen.queryByText(/^Skipped /)).toBeNull();
  });

  it("says the next batch failed and the rest are still waiting", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 60 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    sendRequests
      .mockImplementationOnce((ids: number[]) => Promise.resolve({ sent: ids.length, dry_run: false, outcomes: [] }))
      .mockImplementationOnce(() => Promise.reject(new Error("offline")));
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^60 waiting/ }));
    await userEvent.click(toolbar().getByRole("button", { name: /^Send 60/ }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send 60" }));

    expect(
      await screen.findByText("25 of 60 done. The next batch failed. The rest are still in Waiting, so you can send them from there."),
    ).toBeTruthy();
    sendRequests.mockImplementation(() => Promise.resolve({ sent: 1, dry_run: false, outcomes: [] }));
  });

  it("sends 25 or fewer straight away, without asking", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 25 }, (_, i) => candidate({ id: i + 1, tmdb_id: i + 1, title: `Title ${i + 1}` })),
    );
    renderPage();
    await screen.findByText("Title 1");
    await userEvent.click(screen.getByRole("checkbox", { name: /^25 waiting/ }));

    await userEvent.click(toolbar().getByRole("button", { name: /^Send 25/ }));

    await waitFor(() => expect(sendRequests).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sendRequests.mock.calls[0]?.[0]).toHaveLength(25);
  });

  it("clears every sent title the filters match, not only the page on screen", async () => {
    listRequests.mockResolvedValue(
      Array.from({ length: 130 }, (_, i) =>
        candidate({ id: i + 1, tmdb_id: i + 1, title: `Sent ${i + 1}`, status: "sent" }),
      ),
    );
    renderPage("/requests?tab=sent");
    await screen.findByText("1 to 100 of 130");

    await userEvent.click(screen.getByRole("button", { name: /^Clear all \(130\)/ }));

    await waitFor(() => expect(clearRequests).toHaveBeenCalled());
    expect(clearRequests.mock.calls.flatMap(([ids]) => ids)).toHaveLength(130);
  });

  it("takes several people at once, showing anything any of them wanted", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
      candidate({ id: 3, tmdb_id: 300, title: "Ann Pick", wanters: ["Ann"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    await pickPerson("Mike");
    // Union, not intersection — two people picked means "either of them", or the list would empty.
    expect(screen.getByText("Sarah Pick")).toBeTruthy();
    expect(screen.getByText("Mike Pick")).toBeTruthy();
    expect(screen.queryByText("Ann Pick")).toBeNull();
    // Un-ticking the last name goes back to everyone, rather than showing nothing.
    await pickPerson("Sarah");
    await pickPerson("Mike");
    expect(screen.getByText("Ann Pick")).toBeTruthy();
  });

  it("marks the picked names as pressed and clears them with 'Clear filters'", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    // Nobody picked yet, so there is no chip and everything is on screen.
    expect(screen.queryByText("Sarah (1)")).toBeNull();

    await pickPerson("Sarah");
    expect(screen.getByText("Sarah (1)")).toBeTruthy(); // she is now a chip
    expect(screen.queryByText("Mike Pick")).toBeNull();

    // The same "Clear filters" control that resets the rating/vote floors also drops the names.
    await userEvent.click(
      screen.getByRole("button", { name: "Clear filters" }),
    );
    expect(screen.getByText("Mike Pick")).toBeTruthy();
    expect(screen.queryByText("Sarah (1)")).toBeNull();
  });

  it("takes a person back off with the x on their chip", async () => {
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    expect(screen.queryByText("Mike Pick")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Stop filtering by Sarah" }),
    );

    expect(await screen.findByText("Mike Pick")).toBeTruthy();
  });

  it("says the people filter emptied the tab rather than showing a blank list", async () => {
    // Sarah has nothing waiting, only something sent — picking her on the Sent tab and switching
    // is impossible (tab changes reset the filter), so drive it from a rating floor instead: the
    // point is that an emptied list explains itself for every tab, not just Waiting.
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sent Low",
        status: "sent",
        rating: 5.2,
      }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Sent Lower",
        status: "sent",
        rating: 5.0,
      }),
    ]);
    renderPage("/requests?tab=sent");
    await screen.findByText("Sent Low");
    await openFilters();
    await userEvent.selectOptions(screen.getByLabelText("Rating"), "9+");
    // NOT "Nothing sent yet" — two titles are on file and one control brings them back.
    expect(screen.queryByText(/Nothing sent yet/i)).toBeNull();
    expect(
      screen.getByText(/No sent title clears these filters/i),
    ).toBeTruthy();
  });

  it("offers no 'Wanted by' filter when a single person wanted everything", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "One", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Two", wanters: ["Sarah"] }),
    ]);
    renderPage();
    await screen.findByText("One");
    // Filtering to the only person there is would hide nothing, so no list of names is offered — the
    // search box still finds titles.
    await userEvent.click(screen.getByRole("combobox", { name: /who wanted them/i }));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.queryByRole("option", { name: /^Sarah/ })).toBeNull();
  });

  it("does not pick a person with Enter when no list of names is offered", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, tmdb_id: 100, title: "One", wanters: ["Sarah"] }),
      candidate({ id: 2, tmdb_id: 200, title: "Two", wanters: ["Sarah"] }),
    ]);
    renderPage();
    await screen.findByText("One");

    const box = screen.getByRole("combobox", { name: /who wanted them/i });
    // "sa" matches Sarah, so without the guard Enter would pick her and clear the box.
    await userEvent.type(box, "sa{Enter}");

    expect(screen.queryByRole("button", { name: "Stop filtering by Sarah" })).toBeNull();
    expect(box).toHaveValue("sa");
    expect(box).toHaveAttribute("aria-expanded", "false");
  });

  it("drops a name from the filter once nothing on the tab carries it", async () => {
    // Sarah's only title is sent while her name is ticked. Her chip goes with it, so filtering on
    // her would empty the queue with no visible control to undo — the list falls back to everyone.
    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    renderPage();
    await screen.findByText("Sarah Pick");
    await pickPerson("Sarah");
    expect(screen.queryByText("Mike Pick")).toBeNull();

    listRequests.mockResolvedValue([
      candidate({
        id: 1,
        tmdb_id: 100,
        title: "Sarah Pick",
        status: "sent",
        wanters: ["Sarah"],
      }),
      candidate({ id: 2, tmdb_id: 200, title: "Mike Pick", wanters: ["Mike"] }),
    ]);
    await userEvent.click(
      screen.getByRole("checkbox", { name: /Sarah Pick/i }),
    );
    await userEvent.click(toolbar().getByRole("button", { name: /^Dismiss/i }));
    await waitFor(() => expect(screen.getByText("Mike Pick")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Stop filtering by Sarah" })).toBeNull();
  });

  it("offers no library split when the queue is a single media type", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune", media_type: "movie" }),
      candidate({ id: 2, tmdb_id: 200, title: "Fallout", media_type: "movie" }),
    ]);
    renderPage();
    await screen.findByText("Dune");
    // All movies — a Movies/Shows split would be noise, so it isn't rendered.
    expect(screen.queryByRole("combobox", { name: "Filter by library" })).toBeNull();
  });

  it("keeps rejected titles on their own tab, offered only once something is rejected", async () => {
    listRequests.mockResolvedValue([
      candidate({ id: 1, title: "Dune: Part Two", status: "pending" }),
      candidate({
        id: 2,
        tmdb_id: 200,
        title: "Old Reject",
        status: "rejected",
      }),
    ]);
    renderPage();
    await screen.findByText("Dune: Part Two");
    expect(screen.queryByText("Old Reject")).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Rejected (1)" }));
    expect(screen.getByText("Old Reject")).toBeTruthy();
  });

});
