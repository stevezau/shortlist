import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { LibraryFound, LibraryMatch, LibraryRead } from "@/lib/types";
import { LibraryPage } from "@/pages/library";

const api = vi.hoisted(() => ({
  getAlikeTitles: vi.fn(),
  searchLibraryTitles: vi.fn(),
  readLibrarySearch: vi.fn(),
  getAgentStatus: vi.fn(),
  getSettings: vi.fn(),
  getUsers: vi.fn(),
  putSettings: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...api,
      getLibraryStatus: () => Promise.resolve({ enabled: true, titles: 0, films: 0, ready: 0, problem: null }),
      getLibraryFilters: () =>
        Promise.resolve({ genres: ["Thriller"], age_ratings: [], countries: [], year_min: 1990, year_max: 2026, rated: 2 }),
      getSchedule: () => Promise.resolve({ jobs: [], rows: [] }),
    },
  };
});

function title(id: number, name: string): LibraryMatch {
  return {
    tmdb_id: id,
    media: "movie",
    title: name,
    year: 2020,
    genres: ["Drama"],
    summary: "",
    rating_key: id,
    imdb: 7,
    rt_critic: null,
    rt_audience: null,
    content_rating: "PG",
    minutes: 100,
  };
}

const QUICK: LibraryFound = { named: [], close: [], found: [title(1, "Rainy Harbour")], alike: [], how: "description" };
const READ: LibraryRead = {
  found: [title(2, "Paper Lanterns")],
  read: [
    { key: "max_minutes", name: "110 minutes or shorter" },
    { key: "without:gore", name: "Without gore" },
  ],
};
const MOOD = "/library?q=cosy+film+for+a+rainy+sunday";

function renderAt(at: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{ path: "/library", element: <LibraryPage /> }], { initialEntries: [at] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  /** Whether the AI may read searches is known, and the page shows what follows from it. */
  const settingsRead = async () => {
    await waitFor(() => expect(client.getQueryData(queryKeys.settings)).toBeDefined());
    await act(() => new Promise((done) => setTimeout(done, 0)));
  };
  return { settingsRead };
}

const question = () => screen.findByRole("region", { name: "Let your AI help with searches?" });

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  api.searchLibraryTitles.mockResolvedValue(QUICK);
  api.getAlikeTitles.mockResolvedValue({ ...QUICK, how: "alike" });
  api.readLibrarySearch.mockResolvedValue(READ);
  api.getAgentStatus.mockResolvedValue({ ai_ready: true, library_indexed: true });
  api.getSettings.mockResolvedValue({ "library.ai_search": true });
  api.putSettings.mockResolvedValue({});
  api.getUsers.mockResolvedValue([]);
});

describe("Library search read by the owner's AI", () => {
  it("shows the quick results while the AI reads, then its own", async () => {
    let answer: (read: LibraryRead) => void = () => {};
    api.readLibrarySearch.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    renderAt(`${MOOD}&media=movie&length=120&sort=newest`);

    expect(await screen.findByText("Your AI is reading this search. These are the quick results.")).toBeInTheDocument();
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Look further with AI" })).not.toBeInTheDocument();
    answer(READ);

    expect(await screen.findByRole("heading", { name: "Best matches" })).toBeInTheDocument();
    expect(screen.getByText(/Paper Lanterns/)).toBeInTheDocument();
    expect(screen.queryByText(/Rainy Harbour/)).not.toBeInTheDocument();
    expect(api.readLibrarySearch).toHaveBeenCalledExactlyOnceWith({
      words: "cosy film for a rainy sunday",
      media: "movie",
      max_minutes: 120,
      sort: "newest",
      leave_out: [],
    });
  });

  it("searches again without a part that is taken off, and keeps its titles meanwhile", async () => {
    api.readLibrarySearch.mockResolvedValueOnce(READ).mockReturnValueOnce(new Promise(() => {}));
    renderAt(MOOD);

    await userEvent.click(await screen.findByRole("button", { name: "Take off Without gore" }));

    await waitFor(() =>
      expect(api.readLibrarySearch).toHaveBeenLastCalledWith(expect.objectContaining({ leave_out: ["without:gore"] })),
    );
    expect(screen.getByText(/Paper Lanterns/)).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  it.each<[string, string, Partial<LibraryFound>]>([
    ["a title by its name", "/library?q=harbour", { named: [title(3, "The Harbour: Part Two")] }],
    [
      "nothing but a title to be like",
      "/library?q=like+Harbour",
      { how: "alike", understood: { words: "", parts: [{ kind: "like", name: "Harbour", rest: "" }] } },
    ],
    ["filters alone", "/library?genre=Thriller", { how: "filters", total: 1 }],
    ["titles like one", "/library?q=cosy&like=movie-1&of=Harbour", {}],
  ])("does not ask the AI about %s", async (_what, at, found) => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, ...found });
    const { settingsRead } = renderAt(at);

    // Who a search is for shows once an AI is known to be there. With the results and the settings in as well,
    // anything the AI was to be asked has been asked.
    await screen.findByRole("combobox", { name: "For" });
    await screen.findByText(/Rainy Harbour/);
    await settingsRead();
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
  });

  it("asks about a longer search that only starts like a title", async () => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, named: [title(3, "Harbourside")] });
    renderAt("/library?q=harbour");

    await waitFor(() => expect(api.readLibrarySearch).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("heading", { name: "Titles named “harbour”" })).toBeInTheDocument();
  });

  it("keeps a title spelled like the search, and lists each title once", async () => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, close: [title(3, "Harbourside")] });
    api.readLibrarySearch.mockResolvedValue({ ...READ, found: [title(3, "Harbourside"), title(2, "Paper Lanterns")] });
    renderAt("/library?q=harborside");

    expect(await screen.findByRole("heading", { name: "Best matches" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Titles spelled like “harborside”" })).toBeInTheDocument();
    expect(screen.getAllByText(/Harbourside/)).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Look further with AI" })).toHaveLength(1);
  });

  it("offers to look further once when titles are named and spelled like the search", async () => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, named: [title(3, "Harbourside")], close: [title(4, "Arbour")] });
    renderAt("/library?q=harbour");

    expect(await screen.findByRole("heading", { name: "Best matches" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Titles named “harbour”" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Titles spelled like “harbour”" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Look further with AI" })).toHaveLength(1);
  });

  it("has no empty list when the AI found only what is named already", async () => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, named: [title(3, "Harbourside")] });
    api.readLibrarySearch.mockResolvedValue({ ...READ, found: [title(3, "Harbourside")] });
    renderAt("/library?q=harbour");

    expect(await screen.findByRole("button", { name: "Take off Without gore" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Titles named “harbour”" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Best matches" })).not.toBeInTheDocument();
  });

  it("keeps the quick results and says why when the AI can't answer", async () => {
    api.readLibrarySearch.mockRejectedValueOnce(new ApiError(409, "Your AI account is out of credit."));
    renderAt(MOOD);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "These are the quick results. Your AI account is out of credit.",
    );
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Paper Lanterns/)).toBeInTheDocument();
  });

  it("says so when nothing fits, with the parts to take off", async () => {
    api.readLibrarySearch.mockResolvedValue({ ...READ, found: [] });
    renderAt(MOOD);

    expect(
      await screen.findByText("Your AI found nothing that fits all of this. These are the quick results."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take off Without gore" })).toBeInTheDocument();
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
  });

  it("waits for the AI before saying nothing matches", async () => {
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, found: [] });
    let answer: (read: LibraryRead) => void = () => {};
    api.readLibrarySearch.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    renderAt(MOOD);

    expect(await screen.findByText("Your AI is reading this search.")).toBeInTheDocument();
    expect(screen.queryByText("Nothing in your library matches.")).not.toBeInTheDocument();
    answer({ found: [], read: [] });
    expect(await screen.findByText("Nothing in your library matches.")).toBeInTheDocument();
  });

  it("asks once at the first search by mood, and Turn on lets the AI read that search", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": false });
    renderAt(MOOD);

    expect(await question()).toHaveTextContent("For each search it gets your words and filters, not your titles.");
    expect(screen.getByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
    api.getSettings.mockResolvedValue({ "library.ai_search": true });
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));

    expect(api.putSettings).toHaveBeenCalledWith({ "library.ai_search": true });
    expect(await screen.findByText(/Paper Lanterns/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  it("takes No thanks for an answer, and doesn't ask again", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": false });
    renderAt(MOOD);
    await question();
    await userEvent.click(screen.getByRole("button", { name: "No thanks" }));
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
    cleanup();

    const { settingsRead } = renderAt(MOOD);
    expect(await screen.findByRole("button", { name: "Look further with AI" })).toBeInTheDocument();
    await settingsRead();
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
    expect(api.putSettings).not.toHaveBeenCalled();
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
  });

  it("keeps the question, and says why, when the answer can't be saved", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": false });
    api.putSettings.mockRejectedValue(new ApiError(500, "The database is locked."));
    renderAt(MOOD);
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));

    expect(await screen.findByText(/The database is locked\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Turn on" })).toBeEnabled();
  });

  it("isn't asked about a title by its name", async () => {
    api.getSettings.mockResolvedValue({ "library.ai_search": false });
    api.searchLibraryTitles.mockResolvedValue({ ...QUICK, named: [title(3, "The Harbour")] });
    const { settingsRead } = renderAt("/library?q=harbour");

    await screen.findByRole("combobox", { name: "For" });
    expect(await screen.findByText(/The Harbour/)).toBeInTheDocument();
    await settingsRead();
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Look further with AI" })).not.toBeInTheDocument();
  });

  it("says what an AI adds, and asks and offers nothing, with none connected", async () => {
    api.getAgentStatus.mockResolvedValue({ ai_ready: false });
    api.getSettings.mockResolvedValue({ "library.ai_search": false });
    renderAt(MOOD);

    expect(await screen.findByRole("link", { name: "Connect an AI" })).toBeInTheDocument();
    expect(await screen.findByText(/Rainy Harbour/)).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "For" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Turn on|Look further/ })).not.toBeInTheDocument();
    expect(api.readLibrarySearch).not.toHaveBeenCalled();
  });
});
