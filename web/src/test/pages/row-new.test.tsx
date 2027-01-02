import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import { findRowTemplate } from "@/lib/rows/row-templates";
import type { RowSources } from "@/lib/types";
import { RowEditPage } from "@/pages/row-edit";
import { RowNewPage } from "@/pages/row-new";
import { CONNECTED } from "@/test/support/row-source-fixtures";

const { getUsers, createCollection, getRequestRowSources, createTheme, getSettings, previewTheme } = vi.hoisted(() => ({
  previewTheme: vi.fn(),
  getSettings: vi.fn(),
  createTheme: vi.fn(),
  getUsers: vi.fn(),
  createCollection: vi.fn(),
  getRequestRowSources: vi.fn<() => Promise<RowSources>>(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      createCollection: (body: unknown) => createCollection(body),
      getRequestRowSources: () => getRequestRowSources(),
      getSettings: () => getSettings(),
      listCollections: () => Promise.resolve([]),
      getTrailerStatus: () => Promise.resolve({ on: false, preparing: false, removing: false }),
      getAgentStatus: () =>
        Promise.resolve({ ai_ready: true, web_search_available: false, trending_available: true, library_indexed: true }),
      getThemeCapabilities: () => Promise.resolve({ ai: true }),
      getThemePrompts: () => Promise.resolve({ guidance: "You curate themed rows.", mechanics: "Reply with JSON." }),
      previewTheme: (body: unknown) =>
        // Answers for itself only when a test says so.
        previewTheme(body) ??
        Promise.resolve({
          draft: {
            id: null,
            slug: "heists",
            name: "Heists",
            emoji: "",
            brief: "Heist films",
            origin: "ai",
            media: ["movie"],
            tags: [],
            genres: ["thriller"],
            excluded_genres: [],
            collections: [],
            picks: [],
            rules: {},
            content_hash: "h",
            ai_tokens: 0,
            stats: {},
          },
          stats: { named: 60, resolved: 40, in_library: 30, after_rules: 25 },
          diff: null,
          tokens: 1,
        }),
      createTheme: (body: unknown) => createTheme(body),
    },
  };
});

function person(id: number, username: string, over: Record<string, unknown> = {}) {
  return {
    id,
    username,
    display_name: username,
    slug: username,
    user_type: "shared",
    enabled: true,
    prefs: {},
    ...over,
  };
}

function renderPage(url = "/rows/new", fullEditor = <p>full editor</p>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      { path: "/rows", element: <p>rows list</p> },
      { path: "/rows/new", element: <RowNewPage /> },
      { path: "/rows/new/full", element: fullEditor },
      { path: "/rows/:id", element: <p>row editor</p> },
    ],
    { initialEntries: [url] },
  );
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return client;
}

/** What the full editor's history entry holds. */
function Arrived() {
  return <output data-testid="arrived">{JSON.stringify(useLocation().state)}</output>;
}

describe("RowNewPage", () => {
  beforeEach(() => {
    getUsers.mockReset();
    getSettings.mockReset();
    getSettings.mockResolvedValue({});
    createCollection.mockReset();
    createTheme.mockReset();
    createTheme.mockResolvedValue({ id: 55 });
    previewTheme.mockReset();
    getRequestRowSources.mockReset();
    getUsers.mockResolvedValue([person(1, "sarah"), person(2, "mike")]);
    createCollection.mockResolvedValue({ id: 9 });
    getRequestRowSources.mockResolvedValue(CONNECTED);
  });

  it("adds the starting kind with its template's settings, then opens the row to fine-tune", async () => {
    renderPage();
    await screen.findAllByText(/sarah, mike/);
    await userEvent.click(screen.getByRole("button", { name: "Add row" }));

    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    const body = createCollection.mock.calls[0]![0];
    expect(body).toMatchObject({
      name: "✨ {library_name} Picks",
      build: "per_person",
      audience: "everyone",
      audience_user_ids: [],
      size: 15,
      theme_id: null,
      hub_anchor: {},
    });
    expect(await screen.findByText("row editor")).toBeInTheDocument();
  });

  it("names the row in the language Settings names rows in", async () => {
    getSettings.mockResolvedValue({ "row.language": "da" });
    renderPage("/rows/new?template=popular-here");
    const name = await screen.findByRole("textbox", { name: "Row name" });
    await waitFor(() => expect(name).toHaveValue("👥 Populært på denne server: {library_name}"));

    await userEvent.click(screen.getByRole("button", { name: "Add row" }));
    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]![0]).toMatchObject({ name: "👥 Populært på denne server: {library_name}" });
  });

  it("can't add the row before it knows which language to name it in", async () => {
    getSettings.mockReturnValue(new Promise(() => undefined));
    renderPage();
    await screen.findAllByText(/sarah, mike/);

    expect(screen.getByRole("button", { name: "Add row" })).toBeDisabled();
  });

  it("opens the full editor with the name in that language, however late the settings arrive", async () => {
    let arrive: (settings: object) => void = () => undefined;
    getSettings.mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    const client = renderPage("/rows/new/full?template=from-the-vault", <RowEditPage />);
    await waitFor(() => expect(client.getQueryData(queryKeys.collections)).toEqual([]));
    await act(async () => arrive({ "row.language": "da" }));

    expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue("🕰️ {library_name} fra gemmerne");
  });

  it("sums up a long roster as a count with a Show all disclosure", async () => {
    getUsers.mockResolvedValue(Array.from({ length: 12 }, (_, i) => person(i + 1, `viewer${i + 1}`)));
    renderPage();
    const preview = within(await screen.findByRole("complementary", { name: "Preview" }));
    expect(await preview.findByText(/12 people/)).toBeInTheDocument();
    expect(preview.queryByText(/viewer1, viewer2/)).not.toBeInTheDocument();
    await userEvent.click(preview.getByRole("button", { name: "Show all" }));
    expect(preview.getByText(/viewer1, viewer2/)).toBeInTheDocument();
  });

  it("starts from the kind and the name you pick", async () => {
    renderPage();
    await screen.findAllByText(/sarah, mike/);
    await userEvent.click(screen.getByRole("button", { name: /Because you watched/ }));
    const name = screen.getByRole("textbox", { name: "Row name" });
    expect(name).toHaveValue("🎯 Because you watched {top_seed}");

    await userEvent.clear(name);
    await userEvent.type(name, "Next up for {{user}");
    await userEvent.click(screen.getByRole("button", { name: "Add row" }));

    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]![0]).toMatchObject({ name: "Next up for {user}", media: "movie" });
  });

  it("shows what each person's row will be called", async () => {
    renderPage();
    const field = await screen.findByRole("textbox", { name: "Row name" });
    await userEvent.clear(field);
    await userEvent.type(field, "{{user}'s picks");
    const preview = within(screen.getByText("What each person sees").closest("div")!);
    expect(await preview.findByText("sarah's picks")).toBeInTheDocument();
    expect(preview.getByText("mike's picks")).toBeInTheDocument();
  });

  it("fills {user} with the name their rows show, not the one the owner calls them", async () => {
    getUsers.mockResolvedValue([person(1, "sarah", { display_name: "Sarah H", called: { rows: { name: "Sal" } } })]);
    renderPage();
    const field = await screen.findByRole("textbox", { name: "Row name" });
    await userEvent.clear(field);
    await userEvent.type(field, "{{user}'s picks");
    const preview = within(screen.getByText("What each person sees").closest("div")!);
    expect(await preview.findByText("Sal's picks")).toBeInTheDocument();
  });

  it("lists a name that is the same for everyone once per library, not once per person", async () => {
    renderPage();
    const field = await screen.findByRole("textbox", { name: "Row name" });
    await userEvent.clear(field);
    await userEvent.type(field, "{{library_name} Picks");
    const preview = within(screen.getByText("What each person sees").closest("div")!);
    expect(preview.getAllByText("Movies Picks")).toHaveLength(1);
    expect(preview.queryByText("sarah")).toBeNull();
  });

  it("fills the library into a shared row's name instead of showing the token", async () => {
    const user = userEvent.setup();
    renderPage("/rows/new?template=popular-here");
    const field = await screen.findByLabelText("Row name");
    await user.clear(field);
    await user.type(field, "{{library_name} Picks");
    const preview = screen.getByText("What people see").closest("div")!;
    expect(within(preview).getByText("Movies Picks")).toBeInTheDocument();
    expect(within(preview).getByText("TV Shows Picks")).toBeInTheDocument();
    expect(field).toHaveValue("{library_name} Picks");
  });

  it("puts Rows in the title line instead of a back link above it", async () => {
    renderPage();
    const heading = await screen.findByRole("heading", { level: 1 });
    expect(within(heading).getByRole("link", { name: "Rows" })).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Rows" })).toHaveLength(1);
  });

  it("sends only the people you choose", async () => {
    renderPage();
    await screen.findAllByText(/sarah, mike/);
    const add = screen.getByRole("button", { name: "Add row" });
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    expect(add).toBeDisabled();

    await userEvent.click(await screen.findByRole("switch", { name: "mike" }));
    await userEvent.click(add);

    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]![0]).toMatchObject({ audience: "subset", audience_user_ids: [2] });
  });

  it("names each switch by the name on screen and marks who gets no copy yet", async () => {
    getUsers.mockResolvedValue([
      person(1, "sarah_plex", { display_name: "Sarah" }),
      person(2, "mike", { enabled: false }),
      person(3, "jess", { prefs: { paused: true } }),
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Choose people" }));
    const people = within(screen.getByRole("list", { name: "People" }));

    expect(people.getByRole("switch", { name: "Sarah" })).toBeInTheDocument();
    expect(people.getByText("Shortlist disabled")).toBeInTheDocument();
    expect(people.getByText("Paused")).toBeInTheDocument();
  });

  it("asks who gets the row the way the row editor does", async () => {
    getUsers.mockResolvedValue([person(1, "sarah"), person(2, "mike", { enabled: false })]);
    renderPage();

    const who = within(await screen.findByRole("group", { name: "Who gets this row" }));
    expect(who.getByRole("button", { name: "Everyone" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/^Everyone \(1 person\)\./)).toBeInTheDocument();
    await userEvent.click(who.getByRole("button", { name: "Choose people" }));
    expect(screen.getByRole("button", { name: "Pick at least one person" })).toHaveAttribute("aria-expanded", "true");
  });

  it("says by the button why a row without a name cannot be added", async () => {
    renderPage();
    await userEvent.clear(await screen.findByRole("textbox", { name: "Row name" }));
    const add = screen.getByRole("button", { name: "Add row" });
    expect(add).toBeDisabled();
    expect(add).toHaveAccessibleDescription("Give the row a name.");
  });

  it("chooses a person by their name as well as by the switch", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Choose people" }));
    await userEvent.click(within(screen.getByRole("list", { name: "People" })).getByText("mike"));
    expect(screen.getByRole("switch", { name: "mike" })).toBeChecked();
  });

  it("says what a trailer row still needs, with the way there", async () => {
    renderPage("/rows/new?template=trailers");
    expect(await screen.findByRole("link", { name: "Turn on Titles to ask for first" })).toHaveAttribute(
      "href",
      "/settings/requests#trailers",
    );
  });

  it("says which seasons a seasonal row starts with", async () => {
    renderPage("/rows/new?template=seasonal");
    expect(await screen.findByText(/Starts with films for Valentine’s Day, Halloween and Christmas/)).toBeVisible();
  });

  it("says by the button that nobody is chosen", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Choose people" }));
    expect(screen.getByRole("button", { name: "Add row" })).toHaveAccessibleDescription("Choose at least one person.");
  });

  it("holds Your requests back when nothing can say who asked for what", async () => {
    getRequestRowSources.mockResolvedValue({ ...CONNECTED, overseerr: "off" });
    renderPage("/rows/new?template=your-requests");
    expect(await screen.findByText(/Needs Overseerr, or Radarr/)).toBeInTheDocument();
    const add = screen.getByRole("button", { name: "Add row" });
    expect(add).toBeDisabled();
    // The note above the button says why and links to Settings; the button does not repeat it.
    expect(add).not.toHaveAccessibleDescription();
  });

  it.each(["connected", "unreachable"] as const)("adds Your requests while Overseerr is %s", async (overseerr) => {
    getRequestRowSources.mockResolvedValue({ ...CONNECTED, overseerr });
    const client = renderPage("/rows/new?template=your-requests");
    // The button is also enabled while the sources are still being read, so wait for the answer first.
    await waitFor(() =>
      expect(client.getQueryState(queryKeys.requestRowSources("", null))?.status).toBe("success"),
    );
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(screen.queryByText(/Needs Overseerr/)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Add row" }));

    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]![0]).toMatchObject({ requests_row: true });
  });

  it("sends an AI row to the full editor, where its list is written", async () => {
    renderPage("/rows/new?template=describe-a-row");
    await userEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect(await screen.findByText("full editor")).toBeInTheDocument();
    expect(createCollection).not.toHaveBeenCalled();
  });

  it("keeps the question, name and people when the cadence is switched", async () => {
    renderPage("/rows/new?template=describe-a-row");
    await screen.findAllByText(/sarah, mike/);
    await userEvent.type(screen.getByRole("textbox", { name: "What should this row be?" }), "Heist films");
    await userEvent.click(screen.getByRole("radio", { name: "New list every 7 days" }));
    await userEvent.click(screen.getByRole("radio", { name: "Use my own name" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your name for the row" }), "Weekend picks");
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    await userEvent.click(screen.getByRole("switch", { name: "mike" }));
    await userEvent.click(screen.getByRole("radio", { name: "Keep the same list" }));

    expect(screen.getByRole("textbox", { name: "What should this row be?" })).toHaveValue("Heist films");
    expect(screen.getByRole("textbox", { name: "Your name for the row" })).toHaveValue("Weekend picks");
    expect(screen.getByRole("switch", { name: "mike" })).toBeChecked();
  });

  it.each([
    ["describe-a-row", "It picks a name when it writes the list, such as “🌫️ Small Town Secrets”."],
    ["ai-agent", "It picks a name each time it makes a list, such as “✨ Trending Now”."],
  ])("lets the AI name the row unless the owner has a name, without showing a code: %s", async (id, hint) => {
    renderPage(`/rows/new?template=${id}`, <RowEditPage />);
    await userEvent.type(await screen.findByRole("textbox", { name: "What should this row be?" }), "Heist films");

    expect(screen.getByRole("radio", { name: "Let the AI name it" })).toBeChecked();
    expect(screen.getByText(hint)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/\{theme/);
    expect(screen.queryByText("What each person sees")).not.toBeInTheDocument();

    // Their own name is asked for, and going back needs none.
    await userEvent.click(screen.getByRole("radio", { name: "Use my own name" }));
    expect(screen.getByText("Give the row a name.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "Let the AI name it" }));
    expect(screen.queryByText("Give the row a name.")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: id === "ai-agent" ? "Continue" : "Write the list" }));
    await screen.findByRole("button", { name: "Add row" });
    expect(screen.getByRole("radio", { name: "Let the AI name it" })).toBeChecked();
  });

  it.each([
    ["describe-a-row", "New list every 7 days", "✨ {theme}"],
    ["ai-agent", "Keep the same list", "{theme_emoji} {theme}"],
  ])("gives the AI's name to the kind of list chosen last: %s", async (id, other, name) => {
    renderPage(`/rows/new?template=${id}`, <Arrived />);
    await userEvent.click(await screen.findByRole("radio", { name: "Use my own name" }));
    await userEvent.click(screen.getByRole("radio", { name: "Let the AI name it" }));
    await userEvent.click(screen.getByRole("radio", { name: other }));
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect(JSON.parse((await screen.findByTestId("arrived")).textContent!)).toMatchObject({ name });
  });

  it("keeps no order to write the list in the history entry, so Back or a reload can't bill it again", async () => {
    renderPage(
      "/rows/new?template=describe-a-row",
      <>
        <RowEditPage />
        <Arrived />
      </>,
    );
    await userEvent.type(await screen.findByRole("textbox", { name: "What should this row be?" }), "Heist films");
    await userEvent.click(screen.getByRole("button", { name: "Write the list" }));
    await screen.findByRole("region", { name: /the list/i });

    // The browser brings an entry back with its state, so the order to write must not be in it.
    const kept = JSON.parse(screen.getByTestId("arrived").textContent!) as object;
    expect(kept).toMatchObject({ brief: "Heist films" });
    expect(kept).not.toHaveProperty("write");
  });

  it("writes the list in one press, once, and never sends the question in the row", async () => {
    renderPage("/rows/new?template=describe-a-row", <RowEditPage />);
    const question = await screen.findByRole("textbox", { name: "What should this row be?" });
    // With nothing to write from there is still a next step.
    expect(screen.getByRole("button", { name: "Continue" })).toBeInTheDocument();
    await userEvent.type(question, "Heist films");
    await userEvent.click(screen.getByRole("button", { name: "Write the list" }));

    await screen.findByRole("region", { name: /the list/i });
    expect(screen.getByLabelText("What should this row be?")).toHaveValue("Heist films");
    expect(previewTheme).toHaveBeenCalledTimes(1);
    expect(previewTheme.mock.calls[0]![0]).toMatchObject({ brief: "Heist films" });
    await userEvent.click(screen.getByRole("button", { name: "Add row" }));

    await waitFor(() => expect(createCollection).toHaveBeenCalledTimes(1));
    expect(createCollection.mock.calls[0]![0]).not.toHaveProperty("brief");
  });

  it("carries the question and days into an agent row", async () => {
    renderPage("/rows/new?template=ai-agent", <RowEditPage />);
    await userEvent.type(
      await screen.findByRole("textbox", { name: "What should this row be?" }),
      "Films people are talking about",
    );
    const days = screen.getByRole("spinbutton", { name: "Days between new lists" });
    await userEvent.clear(days);
    await userEvent.type(days, "3");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByLabelText("What should this row do?")).toHaveValue("Films people are talking about");
    expect(screen.getByRole("spinbutton", { name: "New list every" })).toHaveValue(3);
  });

  it.each([
    ["describe-a-row", "Keep the same list"],
    ["ai-agent", "New list every 7 days"],
  ])("opens the AI tile on the right type from each old template link: %s", async (id, radio) => {
    renderPage(`/rows/new?template=${id}`);

    expect(await screen.findByRole("radio", { name: radio })).toBeChecked();
    expect(screen.getByRole("button", { name: /^AI row/ })).toHaveAttribute("aria-pressed", "true");
  });

  it("shows a loading state, not an empty roster, while the people are still loading", async () => {
    getUsers.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(await screen.findByRole("status", { name: "Loading people" })).toBeInTheDocument();
    expect(screen.queryByText(/No one is enabled yet/)).not.toBeInTheDocument();
    expect(screen.queryByText("No one yet")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Everyone" })).not.toBeInTheDocument();
  });

  it("says the people could not be loaded, and Try again loads them", async () => {
    getUsers.mockRejectedValueOnce(new Error("boom"));
    renderPage();
    expect(await screen.findByText(/Couldn’t load your users/)).toBeInTheDocument();
    const preview = within(screen.getByRole("complementary", { name: "Preview" }));
    expect(preview.getByText("Unknown")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findAllByText(/sarah, mike/)).not.toHaveLength(0);
    expect(screen.queryByText(/Couldn’t load your users/)).not.toBeInTheDocument();
  });

  it("shows a failed add and keeps the typed name on the page", async () => {
    createCollection.mockRejectedValue(new Error("boom"));
    renderPage();
    await screen.findAllByText(/sarah, mike/);
    const name = screen.getByRole("textbox", { name: "Row name" });
    await userEvent.clear(name);
    await userEvent.type(name, "Weekend picks");

    await userEvent.click(screen.getByRole("button", { name: "Add row" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t add this row. Try again.");
    expect(name).toHaveValue("Weekend picks");
    expect(screen.queryByText("row editor")).not.toBeInTheDocument();
  });

  it.each([
    ["Continue", "/rows/new?template=describe-a-row", "button", "Continue", "Your name for the row"],
    ["Set every option yourself", "/rows/new", "link", "Set every option yourself", "Name"],
  ] as const)("carries the name and the people chosen into the full editor by %s", async (how, url, role, label, box) => {
    renderPage(url, <RowEditPage />);
    await screen.findAllByText(/sarah, mike/);
    if (how === "Continue") await userEvent.click(screen.getByRole("radio", { name: "Use my own name" }));
    const name = screen.getByRole("textbox", { name: how === "Continue" ? box : "Row name" });
    await userEvent.clear(name);
    await userEvent.type(name, "Weekend picks");
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    await userEvent.click(screen.getByRole("switch", { name: "mike" }));

    await userEvent.click(screen.getByRole(role, { name: label }));

    await screen.findByRole("button", { name: "Add row" });
    expect(screen.getByRole("textbox", { name: box })).toHaveValue("Weekend picks");
    expect(await screen.findByText("1 of 2 people chosen")).toBeInTheDocument();
  });

  it("opens the full editor on the template's own defaults from a direct link", async () => {
    renderPage("/rows/new/full?template=from-the-vault", <RowEditPage />);

    expect(await screen.findByRole("textbox", { name: "Name" })).toHaveValue(findRowTemplate("from-the-vault")!.values.name);
    expect(screen.queryByText(/people chosen/)).not.toBeInTheDocument();
  });

  it("keeps the full editor one link away", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("link", { name: "Set every option yourself" }));
    expect(await screen.findByText("full editor")).toBeInTheDocument();
  });
});
