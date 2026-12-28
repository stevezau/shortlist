import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { RowRenamePage } from "@/pages/row-rename";

const { listCollections, updateCollection, getUsers, getSettings, getThemeCapabilities } = vi.hoisted(() => ({
  getThemeCapabilities: vi.fn((): Promise<unknown> => Promise.resolve({ ai: true, plan: false })),
  listCollections: vi.fn(),
  getSettings: vi.fn((): Promise<Record<string, unknown>> => Promise.resolve({})),
  updateCollection: vi.fn(),
  // Resolved by default so no test reaches for `fetch`, which several of them stub for the stream.
  getUsers: vi.fn((): Promise<unknown[]> => Promise.resolve([])),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const getLibraries = () => Promise.resolve([]);
  return {
    ...actual,
    api: { ...actual.api, listCollections, updateCollection, getUsers, getSettings, getThemeCapabilities, getLibraries },
  };
});

function streamOf(events: object[]) {
  const body = new TextEncoder().encode(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
  let sent = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => (sent ? { done: true, value: undefined } : ((sent = true), { done: false, value: body })),
      }),
    },
  };
}

function renderRename(state: object = { proposedName: "New Name" }, client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[{ pathname: "/rows/7/rename", state }]}>
        <Routes>
          <Route path="/rows/:id/rename" element={<RowRenamePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RowRenamePage — what each person's rename came to", () => {
  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn(); // jsdom has no layout, so no scrolling
    listCollections.mockResolvedValue([{ id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name" }]);
    updateCollection.mockResolvedValue({});
  });
  afterEach(() => vi.unstubAllGlobals());

  it("prefills the saved name after a direct page load without claiming a rename happened", async () => {
    renderRename({});
    expect(await screen.findByDisplayValue("Old Name")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing to rename/)).not.toBeInTheDocument();
    expect(updateCollection).not.toHaveBeenCalled();
  });

  it("offers an AI row the AI's own name", async () => {
    const saved = { id: 7, slug: "ai", name: "Heists", name_template: "Heists", theme_mode: "agent", audience: "everyone", audience_user_ids: [] };
    listCollections.mockResolvedValue([saved]);
    renderRename({});

    expect(await screen.findByRole("textbox", { name: "Your name for the row" })).toHaveValue("Heists");
    await userEvent.click(screen.getByRole("radio", { name: "Let the AI name it" }));
    await userEvent.click(screen.getByRole("button", { name: "Rename on Plex" }));

    await waitFor(() => expect(updateCollection).toHaveBeenCalled());
    expect(updateCollection.mock.calls[0]).toContainEqual(expect.objectContaining({ name_template: "✨ {theme}" }));
  });

  it.each([
    ["one list", { ai: true, plan: false }, "fixed", /when it writes the list/],
    ["a ChatGPT plan only", { ai: false, plan: true }, "fixed", /when it writes the list/],
    ["a theme each", { ai: true, plan: false }, "explore", /for each new theme/],
    ["no AI to name it", { ai: false, plan: false }, "fixed", null],
  ])("says when the AI names a row, and offers it only with an AI: %s", async (_case, ai, theme_mode, hint) => {
    getThemeCapabilities.mockResolvedValue(ai);
    listCollections.mockResolvedValue([
      { id: 7, slug: "ai", name: "Heists", name_template: "Heists", theme_mode, theme_id: 3, audience: "everyone", audience_user_ids: [] },
    ]);
    renderRename({});

    if (hint) {
      expect(await screen.findByText(hint)).toBeInTheDocument();
    } else {
      expect(await screen.findByRole("textbox", { name: "New name" })).toHaveValue("Heists");
      expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    }
  });

  it("keeps a typed draft when the collection refreshes", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderRename({}, client);
    const input = await screen.findByDisplayValue("Old Name");
    await userEvent.clear(input);
    await userEvent.type(input, "My draft");
    listCollections.mockResolvedValue([{ id: 7, slug: "comedy", name: "Refreshed", name_template: "Refreshed" }]);
    await client.invalidateQueries({ queryKey: ["collections"] });
    // The page title shows the row's name, so this proves the refreshed row has rendered.
    expect(await screen.findByText("Refreshed")).toBeInTheDocument();
    expect(screen.getByDisplayValue("My draft")).toBeInTheDocument();
  });

  it("keeps going past one person Plex refused, and says why in plain words", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        streamOf([
          {
            user: "sarah",
            display_name: "Sarah",
            library: "Movies",
            error: "Plex refused 'New Name' in Movies: something in that library already has that name.",
          },
          { user: "mike", display_name: "Mike", old: "Old Name", new: "New Name", libraries: ["Movies"] },
          { done: true, total: 1 },
        ]),
      ),
    );

    renderRename();

    const log = await screen.findByRole("list", { name: /rename results/i });
    expect(within(log).getByText(/Mike/)).toBeInTheDocument();
    expect(within(log).getByText(/Sarah: Plex refused/)).toBeInTheDocument();
    expect(await screen.findByText(/renamed 1 row on Plex/i)).toBeInTheDocument();
    expect(screen.getByText(/1 could not be renamed/i)).toBeInTheDocument();
  });

  it("says a row that takes its name at the next run is not renamed yet", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        streamOf([
          {
            user: "sarah",
            display_name: "Sarah",
            old: "Old Name",
            new: "New Name",
            libraries: ["Movies"],
            next_run: true,
          },
          { done: true, total: 0 },
        ]),
      ),
    );

    renderRename();

    const log = await screen.findByRole("list", { name: /rename results/i });
    expect(within(log).getByText(/at this row's next run/i)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing to rename/i)).not.toBeInTheDocument();
  });

  it("still stops on an error that is not about one person", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        streamOf([
          { error: "Plex isn't reachable." },
          { user: "mike", display_name: "Mike", old: "Old Name", new: "New Name", libraries: ["Movies"] },
          { done: true, total: 1 },
        ]),
      ),
    );

    renderRename();

    expect(await screen.findByText("Plex isn't reachable.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: /rename results/i })).not.toBeInTheDocument();
    expect(screen.queryByText("Mike")).not.toBeInTheDocument();
  });
});

describe("RowRenamePage — where the name was saved", () => {
  const fetchMock = vi.fn();
  const streamed = () => JSON.parse((fetchMock.mock.calls[0]?.[1] as RequestInit).body as string);

  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn();
    // After the editor's save the cached row already carries the new name.
    listCollections.mockResolvedValue([{ id: 7, slug: "comedy", name: "New Name", name_template: "New Name" }]);
    updateCollection.mockReset().mockResolvedValue({});
    fetchMock.mockReset().mockResolvedValue(streamOf([{ done: true, total: 0 }]));
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("streams straight from the old title when the editor already saved the name", async () => {
    renderRename({ proposedName: "New Name", oldTemplate: "{season} picks", alreadySaved: true });

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(streamed()).toEqual({ name_template: "New Name", old_template: "{season} picks" });
    expect(updateCollection).not.toHaveBeenCalled();
  });

  it.each([
    [
      "the stream reports an error",
      () => fetchMock.mockResolvedValue(streamOf([{ error: "Plex isn't reachable." }])),
      "Plex isn't reachable.",
    ],
    [
      "the request fails",
      () => fetchMock.mockRejectedValue(new TypeError("Failed to fetch")),
      "Couldn't reach the Shortlist server. Check that it is running.",
    ],
  ])("says the name was saved but Plex wasn't renamed when %s", async (_, fail, message) => {
    fail();
    renderRename({ proposedName: "New Name", oldTemplate: "{season} picks", alreadySaved: true });

    expect(
      await screen.findByText(
        "Saved. Plex hasn’t been renamed yet; it will be at the next run.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument();
  });

  it.each([
    ["after the editor saved it", { proposedName: "New Name", oldTemplate: "{season} picks", alreadySaved: true }],
    ["from the Rename button", { proposedName: "New Name" }],
  ])("shows a queued rename as queued, not as a failure, %s", async (_, state) => {
    const message = "The new name is saved. The rename is queued.";
    fetchMock.mockResolvedValue(streamOf([{ error: message, queued: true }]));
    renderRename(state);

    expect(await screen.findByText(message)).toHaveAttribute("role", "status");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/at the next run/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/Nothing to rename/)).not.toBeInTheDocument();
  });

  it("still saves the name with the rename deferred, then streams, when it arrives from Rename…", async () => {
    listCollections.mockResolvedValue([{ id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name" }]);
    renderRename({ proposedName: "New Name" });

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(updateCollection).toHaveBeenCalledWith(7, {
      name: "New Name",
      name_template: "New Name",
      defer_rename: true,
    });
    expect(updateCollection.mock.invocationCallOrder[0]).toBeLessThan(fetchMock.mock.invocationCallOrder[0] ?? 0);
    expect(streamed()).toEqual({ name_template: "New Name", old_template: "Old Name" });
  });
});

describe("RowRenamePage — how far a rename reaches, before the button", () => {
  const person = (id: number, enabled = true, departed = false) => ({
    id,
    username: `user${id}`,
    display_name: `User ${id}`,
    enabled,
    departed,
  });

  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn();
    getUsers.mockReset();
  });

  function row(overrides: object) {
    listCollections.mockResolvedValue([
      { id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name", build: "per_person", ...overrides },
    ]);
  }

  it("counts the enabled people a chosen-people row is built for", async () => {
    row({ audience: "subset", audience_user_ids: [1, 2, 3] });
    getUsers.mockResolvedValue([person(1), person(2), person(3, false), person(4)]);
    renderRename({});

    const reach = await screen.findByText("Renames this row for 2 people.");
    const button = screen.getByRole("button", { name: "Rename on Plex" });
    expect(reach.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(button).toBeEnabled();
  });

  it("counts everyone enabled and still on the server for an everyone row", async () => {
    row({ audience: "everyone", audience_user_ids: [] });
    getUsers.mockResolvedValue([person(1), person(2), person(3), person(4, false), person(5, true, true)]);
    renderRename({});

    expect(await screen.findByText("Renames this row for 3 people.")).toBeInTheDocument();
  });

  it("says one person, not one people", async () => {
    row({ audience: "subset", audience_user_ids: [1] });
    getUsers.mockResolvedValue([person(1)]);
    renderRename({});

    expect(await screen.findByText("Renames this row for 1 person.")).toBeInTheDocument();
  });

  it("names the one shared collection for a shared row", async () => {
    row({ build: "shared", audience: "everyone", audience_user_ids: [] });
    getUsers.mockResolvedValue([person(1), person(2), person(3)]);
    renderRename({});

    expect(
      await screen.findByText("Renames this shared row, seen by 3 people."),
    ).toBeInTheDocument();
  });

  it("keeps Rename locked when the count fails to load, and unlocks it on Try again", async () => {
    row({ audience: "everyone", audience_user_ids: [] });
    getUsers.mockRejectedValueOnce(new Error("boom")).mockResolvedValue([person(1)]);
    renderRename({});

    expect(await screen.findByRole("alert")).toHaveTextContent("Rename stays locked until this count loads.");
    expect(screen.getByRole("button", { name: "Rename on Plex" })).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Rename on Plex" })).toBeEnabled());
  });

  it("offers to load the row again when it fails to load", async () => {
    listCollections
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValue([{ id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name" }]);
    getUsers.mockResolvedValue([person(1)]);
    renderRename({});

    expect(await screen.findByText("Couldn’t load this row.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByDisplayValue("Old Name")).toBeInTheDocument();
  });

  it("says only the name changes when nobody enabled has the row", async () => {
    row({ audience: "everyone", audience_user_ids: [] });
    getUsers.mockResolvedValue([person(1, false), person(2, true, true)]);
    renderRename({});

    expect(
      await screen.findByText("Nobody enabled has this row yet, so only its name changes."),
    ).toBeInTheDocument();
  });

  it("holds the Rename button until the count has loaded", async () => {
    row({ audience: "everyone", audience_user_ids: [] });
    let resolveUsers: (value: unknown[]) => void = () => {};
    getUsers.mockImplementation(() => new Promise((resolve) => { resolveUsers = resolve; }));
    renderRename({});

    const button = await screen.findByRole("button", { name: "Rename on Plex" });
    expect(button).toBeDisabled();
    resolveUsers([person(1)]);
    await waitFor(() => expect(button).toBeEnabled());
  });
});

describe("RowRenamePage — after something goes wrong", () => {
  const fetchMock = vi.fn();
  const row = { id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name" };
  const renamed = () =>
    streamOf([
      { user: "mike", display_name: "Mike", old: "Old Name", new: "New Name", libraries: ["Movies"] },
      { done: true, total: 1 },
    ]);
  const body = (call: number) => JSON.parse((fetchMock.mock.calls[call]?.[1] as RequestInit).body as string);
  const heading = () => screen.getByRole("heading", { level: 1 });

  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn();
    listCollections.mockReset().mockResolvedValue([row]);
    updateCollection.mockReset().mockResolvedValue({});
    getSettings.mockClear();
    getUsers.mockReset().mockResolvedValue([]);
    fetchMock.mockReset().mockImplementation(async () => renamed());
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("returns to the form with the typed name when the auto-started save is refused", async () => {
    updateCollection.mockRejectedValueOnce(new ApiError(409, "Another row already has that name."));
    renderRename({ proposedName: "New Name" });

    expect(await screen.findByRole("alert")).toHaveTextContent("Another row already has that name.");
    expect(screen.getByDisplayValue("New Name")).toBeInTheDocument();
    expect(heading()).not.toHaveTextContent("Renaming");

    await userEvent.click(screen.getByRole("button", { name: "Rename on Plex" }));

    expect(await screen.findByText(/renamed 1 row on Plex/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("clears a refused save's error when the next click succeeds", async () => {
    updateCollection.mockRejectedValueOnce(new ApiError(409, "Another row already has that name."));
    renderRename({});

    const button = await screen.findByRole("button", { name: "Rename on Plex" });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Another row already has that name.");
    await userEvent.click(screen.getByRole("button", { name: "Rename on Plex" }));

    expect(await screen.findByText(/renamed 1 row on Plex/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("streams again from the old title, without saving again, after a failed stream", async () => {
    fetchMock.mockImplementationOnce(async () => streamOf([{ error: "Plex isn't reachable." }]));
    renderRename({ proposedName: "New Name" });

    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByText(/renamed 1 row on Plex/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(updateCollection).toHaveBeenCalledTimes(1);
    expect(body(1)).toEqual({ name_template: "New Name", old_template: "Old Name" });
  });

  it("stops saying Renaming once the rename has finished", async () => {
    renderRename({ proposedName: "New Name" });

    await screen.findByText(/renamed 1 row on Plex/i);
    expect(heading()).not.toHaveTextContent("Renaming");
  });

  it.each([
    ["the rows fail to load", () => listCollections.mockRejectedValue(new Error("boom")), "Couldn’t load this row."],
    ["the row is gone", () => listCollections.mockResolvedValue([]), "That row no longer exists."],
  ])("says so, not Renaming, when arriving with a name and %s", async (_, arrange, message) => {
    arrange();
    renderRename({ proposedName: "New Name" });

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(heading()).not.toHaveTextContent("Renaming");
    expect(updateCollection).not.toHaveBeenCalled();
  });

  it.each([
    ["after its own save", { proposedName: "New Name" }],
    ["when the editor already saved", { proposedName: "New Name", oldTemplate: "Old Name", alreadySaved: true }],
  ])("marks Settings, which holds the default row's name, as out of date %s", async (_, state) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["settings"], { "row.name_template": "Old Name" });
    renderRename(state, client);

    await screen.findByText(/renamed 1 row on Plex/i);
    await waitFor(() => expect(client.getQueryState(["settings"])?.isInvalidated).toBe(true));
  });
});

describe("RowRenamePage — the {top_seed} note", () => {
  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn();
    getUsers.mockReset().mockResolvedValue([]);
    getSettings.mockReset().mockResolvedValue({ "recommendations.max_seeds": 12 });
  });

  function row(overrides: object) {
    listCollections.mockResolvedValue([
      { id: 7, slug: "byw", name: "Because {top_seed}", name_template: "Because {top_seed}", ...overrides },
    ]);
  }

  it.each([
    ["its own count", { media: "movie", max_seeds: 5 }, 5],
    ["the server's count when it has none", { media: "movie", max_seeds: null }, 12],
  ])("says how many watches the row is built from, using %s", async (_, overrides, count) => {
    row(overrides);
    renderRename({});

    expect(await screen.findByText(new RegExp(`mix their last ${count} watches`))).toBeInTheDocument();
    expect(screen.queryByText(/Recent watches to match/)).not.toBeInTheDocument();
  });

  it.each([
    ["one film", { media: "movie", max_seeds: 1 }],
    ["one film and one show", { media: "both", max_seeds: 2 }],
  ])("says nothing when the name is already accurate: %s", async (_, overrides) => {
    row(overrides);
    renderRename({});

    await screen.findByText(/Nobody enabled has this row yet/);
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    expect(screen.queryByText(/names one title/)).not.toBeInTheDocument();
  });
});

describe("RowRenamePage — an old history entry", () => {
  beforeEach(() => {
    Element.prototype.scrollTo = vi.fn(); // jsdom has no layout, so no scrolling
    listCollections.mockResolvedValue([{ id: 7, slug: "comedy", name: "Old Name", name_template: "Old Name" }]);
    updateCollection.mockResolvedValue({});
  });
  afterEach(() => vi.unstubAllGlobals());

  function History() {
    const navigate = useNavigate();
    return (
      <>
        <button onClick={() => navigate("/elsewhere")}>Leave</button>
        <button onClick={() => navigate(-1)}>Back</button>
      </>
    );
  }

  it("shows the form on a later visit, and renames nothing without a click", async () => {
    const fetchMock = vi.fn().mockResolvedValue(streamOf([{ done: true, renamed: 1 }]));
    vi.stubGlobal("fetch", fetchMock);
    updateCollection.mockClear();
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={[{ pathname: "/rows/7/rename", state: { proposedName: "New Name" } }]}>
          <History />
          <Routes>
            <Route path="/rows/:id/rename" element={<RowRenamePage />} />
            <Route path="/elsewhere" element={<p>Elsewhere</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    await userEvent.click(screen.getByRole("button", { name: "Leave" }));
    await screen.findByText("Elsewhere");
    await userEvent.click(screen.getByRole("button", { name: "Back" }));

    expect(await screen.findByRole("button", { name: "Rename on Plex" })).toBeInTheDocument();
    expect(updateCollection).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
