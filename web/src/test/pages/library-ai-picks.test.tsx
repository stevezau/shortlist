import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { AgentRun, AgentStatus, User } from "@/lib/types";
import { LibraryPage } from "@/pages/library";

const api = vi.hoisted(() => ({
  getLibraryStatus: vi.fn(),
  searchLibraryTitles: vi.fn(),
  getAlikeTitles: vi.fn(),
  readLibrarySearch: vi.fn(),
  getLibraryFilters: vi.fn(),
  getAgentStatus: vi.fn(),
  getUsers: vi.fn(),
  tryAgentRow: vi.fn(),
  getAgentRun: vi.fn(),
  getSettings: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...api, getSchedule: () => Promise.resolve({ jobs: [], rows: [] }) } };
});

const READY = {
  ai_ready: true,
  web_search_available: false,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: false,
} as AgentStatus;

const SARAH = { id: 3, username: "sarah", enabled: true } as User;
const OFF = { id: 4, username: "olduser", enabled: false } as User;

const RAIN = {
  tmdb_id: 1,
  media: "movie",
  title: "Rainy Harbour",
  year: 2020,
  genres: ["Drama"],
  summary: "",
  rating_key: 1,
  imdb: 7,
  rt_critic: null,
  rt_audience: null,
  content_rating: "PG",
  minutes: 100,
};
const HEAT = { media: "movie", tmdb_id: 949, title: "Heat", year: 1995, reason: "Tense and clever.", rating_key: 12 };

function run(patch: Partial<AgentRun> = {}): AgentRun {
  return {
    id: 5,
    user_id: null,
    status: "ok",
    name: "Clever Thrillers",
    idea: "Heists that go wrong.",
    picks: [HEAT],
    missing: [],
    steps: [
      { tool: "search_library", asked: "from 2024 to 2026", found: 42, held: null, order: null, names: ["Heat (1995)", "Ronin (1998)"] },
      { tool: "build_row", asked: "", found: 1, held: null, order: null, names: [] },
    ],
    tokens: 1200,
    error: null,
    started_at: "2026-12-28T01:00:00Z",
    finished_at: "2026-12-28T01:00:40Z",
    ...patch,
  } as AgentRun;
}

let client: QueryClient;
/** The settings are in, and the page shows what follows from them. */
const settingsRead = async () => {
  await waitFor(() => expect(client.getQueryData(queryKeys.settings)).toBeDefined());
  await act(() => new Promise((done) => setTimeout(done, 0)));
};

function renderAt(at: string) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      { path: "/library", element: <LibraryPage /> },
      { path: "/rows/new/full", element: <p>The row editor</p> },
    ],
    { initialEntries: [at] },
  );
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const box = () => screen.findByRole("searchbox");
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const searchButton = () => screen.getByRole("button", { name: "Search" });
const chooseSarah = async () => {
  await screen.findByRole("option", { name: "sarah" });
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "For" }), "sarah");
};
const addressOf = (router: ReturnType<typeof renderAt>) => new URLSearchParams(router.state.location.search);

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  api.getSettings.mockResolvedValue({});
  api.getLibraryStatus.mockResolvedValue({
    enabled: true,
    titles: 100,
    films: 60,
    ready: 100,
    problem: null,
    reading: false,
    live: true,
    checked_at: null,
    updated_at: null,
  });
  api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RAIN], alike: [], how: "description" });
  api.getLibraryFilters.mockResolvedValue({ genres: ["Crime"], age_ratings: [], countries: [], year_min: 1990, year_max: 2026, rated: 1 });
  api.getAlikeTitles.mockResolvedValue({ named: [], close: [], found: [RAIN], how: "alike" });
  api.getAgentStatus.mockResolvedValue(READY);
  api.getUsers.mockResolvedValue([SARAH, OFF]);
  api.tryAgentRow.mockResolvedValue({ run_id: 5 });
  api.getAgentRun.mockResolvedValue(run());
});

describe("Library search for one person", () => {
  it("picks from what they watched, leaving those titles out, once Search is pressed", async () => {
    const router = renderAt("/library?q=cosy+films");
    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    await chooseSarah();

    expect(screen.queryByText(/Rainy Harbour/)).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "olduser" })).not.toBeInTheDocument();
    expect(
      screen.getByText(/Your AI goes by what sarah has watched and leaves those titles out\. Takes a minute or two\./),
    ).toBeInTheDocument();
    expect(screen.getByText("Press Search to pick for sarah.")).toBeInTheDocument();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
    api.getAgentRun.mockResolvedValue(run({ user_id: 3 }));
    await userEvent.click(searchButton());

    expect(await screen.findByRole("heading", { name: "Picked for sarah" })).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Titles" })).getByText("Tense and clever.")).toBeInTheDocument();
    expect(api.tryAgentRow.mock.calls).toEqual([
      [
        {
          prompt: "cosy films",
          scope: "person",
          user_id: 3,
          media: "both",
          tools: ["trending", "similar", "popular", "watchlist"],
          watched_pct: 0,
          max_steps: 14,
          max_tokens: 250_000,
        },
      ],
    ]);
    expect(router.state.location.search).toBe("?q=cosy+films&for=3&run=5");
    expect(screen.queryByRole("combobox", { name: "Sort by" })).not.toBeInTheDocument();
  });

  it("sends the words as typed, with filters read from them shown as tags", async () => {
    renderAt("/library?for=3");
    await userEvent.type(await box(), "new films about heists{Enter}");

    await waitFor(() => expect(api.tryAgentRow).toHaveBeenCalled());
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({ prompt: "new films about heists", media: "movie" });
    expect(screen.getByRole("button", { name: "Take off Films" })).toBeInTheDocument();
    expect(await box()).toHaveValue("new films about heists");
  });

  it("starts from an example when nothing is typed", async () => {
    renderAt("/library?for=3");
    await press("Good titles they have probably missed");

    await waitFor(() => expect(api.tryAgentRow).toHaveBeenCalledTimes(1));
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({ prompt: "Good titles they have probably missed", user_id: 3 });
    expect(await box()).toHaveValue("Good titles they have probably missed");
  });

  it("doesn't search the ordinary way, or have the AI read the search as well", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": true });
    renderAt("/library?q=clever+thrillers&for=3&run=5");
    await screen.findByRole("heading", { name: "Picked by your AI" });

    expect(api.searchLibraryTitles.mock.calls.filter(([words]) => words !== "")).toEqual([]);
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
  });

  it("goes back to the ordinary results of the same words for Anyone", async () => {
    renderAt("/library?q=clever+thrillers&for=3&run=5");
    await screen.findByRole("option", { name: "sarah" });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "For" }), "Anyone");

    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("clever thrillers", null, {});
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("makes a row for that person only", async () => {
    api.getAgentRun.mockResolvedValue(run({ user_id: 3 }));
    const router = renderAt("/library?q=clever+thrillers&for=3&media=movie&run=5");
    await screen.findByRole("option", { name: "sarah" });
    await press("Make this a weekly row");

    expect(await screen.findByText("The row editor")).toBeInTheDocument();
    expect(router.state.location.state).toMatchObject({
      agent_prompt: "clever thrillers",
      agent_scope: "person",
      media: "movie",
      audience: "subset",
      audience_user_ids: [3],
      watched_pct: 0,
      agent_max_steps: 14,
      agent_max_tokens: 250_000,
    });
  });

  it.each([
    ["can't be read", () => api.getUsers.mockRejectedValue(new ApiError(500, "The list of people failed."))],
    ["no longer has them", () => api.getUsers.mockResolvedValue([{ ...SARAH, enabled: false }])],
  ])("never turns one person's list into a request or a row for everyone when Users %s", async (_why, arrange) => {
    arrange();
    api.getAgentRun.mockResolvedValue(run({ user_id: 3, person: "sarah" }));
    renderAt("/library?q=clever+thrillers&for=3&run=5");

    expect(await screen.findByRole("heading", { name: "Picked for sarah" })).toBeInTheDocument();
    expect(await screen.findByText(/The list of people failed\.|turned off or gone\. Choose someone/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "For" })).not.toHaveDisplayValue("Anyone");
    expect(screen.queryByRole("button", { name: "Make this a weekly row" })).not.toBeInTheDocument();
    await userEvent.click(searchButton());
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it.each([
    ["films or shows", () => press("Shows")],
    ["a filter", async () => {
      await press("Filters");
      await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Genre" }), "Crime");
    }],
  ])("clears the list when %s is changed, so a row is never made for another search", async (_what, act) => {
    const router = renderAt("/library?q=clever+thrillers&for=3&run=5");
    await screen.findByRole("heading", { name: "Picked by your AI" });

    await act();

    expect(screen.queryByRole("heading", { name: "Picked by your AI" })).not.toBeInTheDocument();
    expect(addressOf(router).has("run")).toBe(false);
    expect(await screen.findByText("Press Search to pick for sarah.")).toBeInTheDocument();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("searches the ordinary way once no AI is connected", async () => {
    api.getAgentStatus.mockResolvedValue({ ...READY, ai_ready: false });
    renderAt("/library?q=clever+thrillers&for=3");

    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "For" })).not.toBeInTheDocument();
  });

  it("leaves the way back to Anyone when it can't be told whether an AI is connected", async () => {
    api.getAgentStatus.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderAt("/library?q=clever+thrillers&for=3");
    expect(await screen.findByText(/The database is locked\./)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "For" }), "Anyone");

    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
  });

  it("says to read the libraries first when they haven't been", async () => {
    api.getAgentStatus.mockResolvedValue({ ...READY, library_indexed: false });
    renderAt("/library?q=clever+thrillers&for=3");

    expect(await screen.findByText(/hasn’t read your libraries yet\. Press Check now first\./)).toBeInTheDocument();
    await screen.findByRole("option", { name: "sarah" });
    await userEvent.click(searchButton());
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it.each([
    ["an AI paid for by use", {}, true],
    ["a plan", { "curator.provider": "plan" }, false],
  ])("says it may cost money with %s", async (_what, settings, said) => {
    api.getSettings.mockResolvedValue(settings);
    renderAt("/library?for=3");
    await screen.findByText(/Your AI goes by what sarah has watched/);
    await settingsRead();
    expect(screen.queryByText(/may cost money/) !== null).toBe(said);
  });
});

describe("Look further", () => {
  it("is offered when all there is are titles like the one named", async () => {
    const alike = { named: [], close: [], found: [], alike: [RAIN], alike_to: { ...RAIN, title: "Quiet Harbour" } };
    api.searchLibraryTitles.mockResolvedValue({ ...alike, how: "description" });
    renderAt("/library?q=films+as+gentle+as+Quiet+Harbour");

    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Look further with AI" })).toBeInTheDocument();
  });

  it("sits above the first results, where a list the AI didn't choose offers no row", async () => {
    renderAt("/library?q=clever+thrillers");
    const button = await screen.findByRole("button", { name: "Look further with AI" });

    const first = await screen.findByText(/Rainy Harbour/);
    expect(button.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Make this a weekly row" })).not.toBeInTheDocument();
  });

  it.each([
    ["a search that is only filters", "/library?genre=Crime"],
    ["More like this", "/library?q=clever+thrillers&like=movie-1&of=Rainy+Harbour+(2020)"],
  ])("isn't offered when nothing matches %s", async (_what, at) => {
    const nothing = { named: [], close: [], found: [], how: "description" };
    api.searchLibraryTitles.mockResolvedValue(nothing);
    api.getAlikeTitles.mockResolvedValue(nothing);
    renderAt(at);
    expect(await screen.findByText("Nothing in your library matches.")).toBeInTheDocument();
    // The AI is known to be connected once For is there.
    expect(await screen.findByRole("combobox", { name: "For" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Look further with AI" })).not.toBeInTheDocument();
  });

  it("runs the longer search on the same words above the first results, then takes their place", async () => {
    let finish = (_: AgentRun) => {};
    api.getAgentRun.mockReturnValue(new Promise<AgentRun>((resolve) => (finish = resolve)));
    const router = renderAt("/library?q=clever+thrillers&genre=Crime&media=movie");
    await press("Look further with AI");

    const doing = await screen.findByRole("region", { name: "Looking for titles" });
    expect(within(doing).getByText("clever thrillers, Crime")).toBeInTheDocument();
    expect(doing.parentElement).toHaveFocus();
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(doing.compareDocumentPosition(screen.getByText(/Rainy Harbour/)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Look further with AI" })).not.toBeInTheDocument();
    expect(searchButton()).toBeDisabled();
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({
      prompt: "clever thrillers, Crime",
      scope: "everyone",
      media: "movie",
      user_id: null,
      tools: ["trending", "similar", "popular"],
    });
    finish(run());

    expect(await screen.findByRole("heading", { name: "Picked by your AI" })).toBeInTheDocument();
    expect(screen.queryByText(/Rainy Harbour/)).not.toBeInTheDocument();
    await waitFor(() => expect(addressOf(router).get("run")).toBe("5"));
  });

  it("gives the first results back with Back, and with Search on the same words", async () => {
    const router = renderAt("/library?q=clever+thrillers");
    await press("Look further with AI");
    await screen.findByRole("heading", { name: "Picked by your AI" });
    await act(() => router.navigate(-1));
    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();

    await act(() => router.navigate(1));
    await screen.findByRole("heading", { name: "Picked by your AI" });
    await userEvent.click(searchButton());
    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(router.state.location.search).toBe("?q=clever+thrillers");
    expect(api.tryAgentRow).toHaveBeenCalledTimes(1);
  });

  it("shows the year once for a title Plex names with its year", async () => {
    const made = run();
    api.getAgentRun.mockResolvedValue({ ...made, picks: [{ ...made.picks[0]!, title: "Lost in Space (2018)", year: 2018 }] });
    renderAt("/library?q=clever+thrillers&run=5");

    const list = await screen.findByRole("list", { name: "Titles" });
    expect(within(list).getByText("Lost in Space (2018)")).toBeInTheDocument();
  });

  it("gives the first results back from the page", async () => {
    const router = renderAt("/library?q=clever+thrillers&run=5");
    await userEvent.click(await screen.findByRole("link", { name: "Back to the first results" }));

    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Picked by your AI" })).not.toBeInTheDocument();
    expect(router.state.location.search).toBe("?q=clever+thrillers");
    expect(await box()).toHaveFocus();
  });

  it("is offered when nothing matches, with what it costs", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [], how: "description" });
    renderAt("/library?q=slow+sad+heists");
    expect(await screen.findByText("Nothing in your library matches.")).toBeInTheDocument();
    expect(await screen.findByText(/Takes a minute or two\. It uses your AI provider, which may cost money\./)).toBeInTheDocument();
    await press("Look further with AI");

    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({ prompt: "slow sad heists", user_id: null });
  });

  it.each([
    ["for a person", "/library?q=clever+thrillers&genre=Crime&for=3&run=5"],
    ["for anyone", "/library?q=clever+thrillers&genre=Crime&run=5"],
  ])("holds what it is looking for still until it is done, %s", async (_who, at) => {
    let finish = (_: AgentRun) => {};
    api.getAgentRun.mockResolvedValueOnce(run({ status: "running", picks: [], finished_at: null }));
    api.getAgentRun.mockReturnValue(new Promise<AgentRun>((resolve) => (finish = resolve)));
    renderAt(at);
    await screen.findByRole("region", { name: "Looking for titles" });
    const held = () => [
      screen.getByRole("combobox", { name: "For" }),
      screen.getByRole("button", { name: "Films" }),
      screen.getByRole("button", { name: "Clear filters" }),
      screen.getByRole("button", { name: "Take off Crime" }),
    ];
    await screen.findByRole("combobox", { name: "For" });
    for (const control of held()) expect(control).toBeDisabled();
    await waitFor(() => expect(api.getAgentRun).toHaveBeenCalledTimes(2), { timeout: 5000 });
    await act(async () => finish(run({ user_id: at.includes("for=3") ? 3 : null })));

    await screen.findByRole("heading", { name: /^Picked/ });
    for (const control of held()) expect(control).toBeEnabled();
  });

  it("is dropped when something else is searched for before it has started", async () => {
    let begin = (_: { run_id: number }) => {};
    api.tryAgentRow.mockReturnValue(new Promise((resolve) => (begin = resolve)));
    const router = renderAt("/library?q=clever+thrillers");
    await press("Look further with AI");
    await screen.findByRole("region", { name: "Looking for titles" });
    await userEvent.clear(await box());
    await userEvent.type(await box(), "quiet films{Enter}");
    await waitFor(() => expect(addressOf(router).get("q")).toBe("quiet films"));
    expect(screen.queryByRole("region", { name: "Looking for titles" })).not.toBeInTheDocument();

    await act(async () => begin({ run_id: 5 }));

    expect(router.state.location.search).toBe("?q=quiet+films");
    expect(screen.queryByRole("heading", { name: "Picked by your AI" })).not.toBeInTheDocument();
  });

  it("goes on through another order and a look at More like this", async () => {
    api.getAgentRun.mockResolvedValue(run({ status: "running", picks: [], finished_at: null }));
    const router = renderAt("/library?q=clever+thrillers&run=5");
    await screen.findByRole("region", { name: "Looking for titles" });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Sort by" }), "Newest first");
    expect(screen.getByRole("region", { name: "Looking for titles" })).toBeInTheDocument();

    await userEvent.click(await screen.findByRole("button", { name: "More like this" }));
    expect(await screen.findByRole("heading", { name: "Like Rainy Harbour (2020)" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Looking for titles" })).not.toBeInTheDocument();
    // Another film or show choice from here would lose the run on the way back.
    expect(screen.getByText("Your AI is still working on your search.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Films" })).toBeDisabled();
    await userEvent.click(screen.getByRole("link", { name: "Back to your search" }));

    expect(await screen.findByRole("region", { name: "Looking for titles" })).toBeInTheDocument();
    expect(addressOf(router).get("run")).toBe("5");
  });

  it("says why it could not start, and keeps the results", async () => {
    api.tryAgentRow.mockRejectedValue(new ApiError(409, "Another try is still running. Wait for it to finish."));
    renderAt("/library?q=clever+thrillers");
    await press("Look further with AI");

    expect(await screen.findByText(/Another try is still running/)).toBeInTheDocument();
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Look further with AI" })).toBeInTheDocument();
  });

  it("says to narrow the search when the AI ran out of room, with what it looked up and the results", async () => {
    api.getAgentRun.mockResolvedValue(run({ status: "capped", picks: [], error: "Used all its tokens." }));
    renderAt("/library?q=clever+thrillers&run=5");

    expect(await screen.findByRole("alert")).toHaveTextContent("Ask for something narrower.");
    expect(screen.getByText("42 titles")).toBeInTheDocument();
    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
  });

  it("says when an answer is no longer kept, with nothing to retry", async () => {
    api.getAgentRun.mockRejectedValue(new ApiError(404, "No such run."));
    renderAt("/library?q=clever+thrillers&run=999");

    expect(
      await screen.findByText("That answer is no longer kept. Press Look further with AI to ask again."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Look further with AI" })).toBeInTheDocument();
  });

  it("keeps the list after a reload, without searching or asking the AI again", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": true });
    renderAt("/library?q=clever+thrillers&run=5");

    expect(await screen.findByRole("heading", { name: "Picked by your AI" })).toBeInTheDocument();
    expect(await box()).toHaveValue("clever thrillers");
    expect(api.tryAgentRow).not.toHaveBeenCalled();
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
    expect(api.searchLibraryTitles).not.toHaveBeenCalledWith("clever thrillers", null, {});
  });
});

describe("What the AI did", () => {
  it("shows each look-up as it happens: what was asked for, what came back and what it does now", async () => {
    const step = {
      tool: "search_library",
      asked: "Comedy, up to 100 minutes",
      terms: ["Comedy", "up to 100 minutes"],
      found: 25,
      held: null,
      order: null,
      names: ["Heat (1995)"],
      rating_keys: [1, 2, 3, 4, 5, 6],
      seen: 41,
    };
    api.getAgentRun.mockResolvedValue(run({ status: "running", steps: [step], picks: [], finished_at: null }));
    renderAt("/library?q=clever+thrillers&for=3&run=5");

    const doing = await screen.findByRole("region", { name: "Looking for titles" });
    expect(await within(doing).findByText("Searched your library")).toBeInTheDocument();
    expect(within(doing).getByText("clever thrillers")).toBeInTheDocument();
    expect(within(doing).getByText("Comedy")).toBeInTheDocument();
    expect(within(doing).getByText("up to 100 minutes")).toBeInTheDocument();
    expect(within(doing).getByText("25 titles")).toBeInTheDocument();
    expect(doing.querySelectorAll("img")).toHaveLength(6);
    expect(within(doing).getByText("+19")).toBeInTheDocument();
    expect(within(doing).getByText("Choosing from 41 titles")).toBeInTheDocument();
    expect(within(doing).getByText(/, 1 look-up$/)).toBeInTheDocument();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("puts the list first and folds the look-ups away, without the step that hands the list over", async () => {
    renderAt("/library?q=clever+thrillers&run=5");

    const summary = await screen.findByText("How it got here");
    expect(summary.closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText("1 look-up")).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Titles" });
    expect(list.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("opens to what it took and the titles a look-up found, and says how many are not named", async () => {
    renderAt("/library?q=clever+thrillers&run=5");
    await userEvent.click(await screen.findByText("How it got here"));
    await userEvent.click(await screen.findByText("42 titles"));

    expect(screen.getByText("Ronin (1998)")).toBeVisible();
    expect(screen.getByText("and 40 more")).toBeVisible();
    expect(screen.getByText("40 seconds, 1,200 tokens")).toBeVisible();
    // A run from before the parts of a request were kept.
    expect(screen.getByText("from 2024 to 2026")).toBeVisible();
  });
});

describe("Old Let AI pick addresses", () => {
  it.each([
    ["/library?tab=ai&ask=Clever+thrillers&for=3&run=5", "?for=3&run=5&q=Clever+thrillers"],
    ["/library?tab=ai&q=heists&media=movie", "?q=heists&media=movie"],
    // The request says the filters already.
    ["/library?tab=ai&q=heists&genre=Crime&sort=newest&ask=heists,+Crime&media=movie", "?q=heists%2C+Crime&sort=newest&media=movie"],
    ["/library?tab=ai", ""],
  ])("%s opens as the same search", async (old, now) => {
    const router = renderAt(old);
    await waitFor(() => expect(router.state.location.search).toBe(now));
  });
});
