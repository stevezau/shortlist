import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { LibraryFilterOptions, LibraryFound, LibraryStatus } from "@/lib/types";
import { LibraryPage } from "@/pages/library";
import { RowEditPage } from "@/pages/row-edit";

const api = vi.hoisted(() => ({
  getLibraryStatus: vi.fn(),
  searchLibraryTitles: vi.fn(),
  getAlikeTitles: vi.fn(),
  getLibraryFilters: vi.fn(),
  runJob: vi.fn(),
  getAgentStatus: vi.fn(),
  getAgentRuns: vi.fn(),
  getUsers: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...api,
      getSettings: () => Promise.resolve({}),
      listCollections: () => Promise.resolve([]),
      getLibraries: () => Promise.resolve([]),
      getSeasons: () => Promise.resolve([]),
      getSeasonPresets: () => Promise.resolve([]),
      getImageProvider: () => Promise.resolve({ capable: false, provider: "", reason: "" }),
      getSchedule: () => Promise.resolve({ jobs: [{ kind: "library.index", cron: "25 */6 * * *" }], rows: [] }),
      getPrivacyStatus: () => Promise.reject(new Error("no privacy read")),
    },
  };
});

const STATUS: LibraryStatus = {
  enabled: true,
  titles: 15072,
  films: 11204,
  ready: 15072,
  problem: null,
  reading: false,
  live: true,
  checked_at: "2026-12-27T04:10:00Z",
  updated_at: new Date(Date.now() - 4 * 60_000).toISOString(),
};

const HEAT = {
  tmdb_id: 949,
  media: "movie" as const,
  title: "Heat",
  year: 1995,
  genres: ["Crime", "Drama"],
  summary: "A thief and a detective.",
  rating_key: 12,
  imdb: 8.3,
  rt_critic: 8.7,
  rt_audience: 9.2,
  content_rating: "R",
};
const OPTIONS: LibraryFilterOptions = {
  genres: ["Crime", "Drama"],
  age_ratings: ["PG", "R"],
  countries: ["France", "United States of America"],
  year_min: 1990,
  year_max: 2000,
  rated: 2,
};
const RONIN = { ...HEAT, tmdb_id: 8195, title: "Ronin", year: 1998, rating_key: 13 };
const FOUND: LibraryFound = { named: [HEAT], close: [], found: [RONIN], how: "description" };

const AGENT = {
  ai_ready: true,
  web_search_available: false,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: false,
};

function renderAt(at = "/library") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      { path: "/library", element: <LibraryPage /> },
      { path: "/rows/new/full", element: <RowEditPage /> },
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

const prompt = () => screen.findByRole("textbox", { name: "What should this row do?" });

beforeEach(() => {
  vi.resetAllMocks();
  api.getLibraryStatus.mockResolvedValue(STATUS);
  api.searchLibraryTitles.mockResolvedValue(FOUND);
  api.getAlikeTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "alike" });
  api.getLibraryFilters.mockResolvedValue(OPTIONS);
  api.getAgentStatus.mockResolvedValue(AGENT);
  api.getUsers.mockResolvedValue([]);
  api.getAgentRuns.mockResolvedValue({ runs: [] });
});

describe("LibraryPage: status", () => {
  it("says what is read, and when it last changed and was checked", async () => {
    renderAt();
    expect(await screen.findByText(/15,072 titles read: 11,204 films and 3,868 shows\./)).toBeInTheDocument();
    expect(screen.getByText("All ready to search by description.")).toBeInTheDocument();
    expect(screen.getByText("Last change picked up 4m ago.")).toBeInTheDocument();
    expect(screen.getByText(/^Last full check .+ at .+\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/Plex isn’t sending changes/)).not.toBeInTheDocument();
  });

  it.each([
    [{ ready: 9120, reading: true }, "Reading what they are about: 9,120 of 15,072 done."],
    [{ ready: 9120 }, "9,120 of 15,072 ready to search by description. Press Check now to read the rest."],
    [{ titles: 0, films: 0, ready: 0, checked_at: null, updated_at: null }, "Shortlist hasn’t read your libraries yet."],
    [{ problem: "The model is missing." }, "The model is missing."],
    [
      { live: false },
      "Plex isn’t sending changes right now, so new titles are picked up by the check every 6 hours.",
    ],
  ])("with %o says %s", async (patch, words) => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, ...patch });
    renderAt();
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.queryByText("All ready to search by description.") === null).toBe(
      "ready" in patch || "titles" in patch || "problem" in patch,
    );
  });

  it("with comparison off says so and links to where it is turned on", async () => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, enabled: false });
    renderAt();
    expect(await screen.findByText(/Search by description is off\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Turn it on" })).toHaveAttribute("href", "/settings#sources");
  });

  it("Check now starts the library job in the background and shows it running", async () => {
    api.runJob.mockResolvedValue({ id: 1, status: "queued" });
    renderAt();
    const button = await screen.findByRole("button", { name: "Check now" });
    await userEvent.click(button);
    expect(api.runJob).toHaveBeenCalledWith("library.index", {}, true);
    await waitFor(() => expect(button).toBeDisabled());
  });

  it("a finished check frees the button", async () => {
    api.runJob.mockResolvedValue({ id: 1, status: "queued" });
    renderAt();
    const button = await screen.findByRole("button", { name: "Check now" });

    await userEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, checked_at: "2026-12-27T05:00:00Z" });
    api.getLibraryFilters.mockResolvedValue({ ...OPTIONS, genres: [...OPTIONS.genres, "Western"] });

    await waitFor(() => expect(button).toBeEnabled(), { timeout: 8000 });
    expect(await screen.findByRole("option", { name: "Western" })).toBeInTheDocument();
  });

  it("has no tabs and explains how search works", async () => {
    renderAt("/library?tab=try");
    expect(await screen.findByRole("searchbox", { name: "Title, person or description" })).toBeInTheDocument();
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.getByText("How search works")).toBeInTheDocument();
    expect(screen.getByText("Nothing leaves your server.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Read more", hidden: true })).toHaveAttribute(
      "href",
      "https://shortlistapp.dev/guides/title-sources/#search-your-library",
    );
  });
});

describe("LibraryPage: search", () => {
  it("searches from the box, puts it in the address and heads the two lists", async () => {
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person or description" }), "heat{Enter}");
    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Closest matches" })).toBeInTheDocument();
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("heat", null, {});
    expect(router.state.location.search).toBe("?q=heat");
  });

  it("turns typed words into filters and empties the box", async () => {
    api.getLibraryFilters.mockResolvedValue({ ...OPTIONS, genres: ["Drama", "Science Fiction"] });
    const router = renderAt();
    await screen.findByRole("option", { name: "Science Fiction" });
    const box = screen.getByRole("searchbox", { name: "Title, person or description" });

    await userEvent.type(box, "sci-fi with rating above 7{Enter}");

    expect(screen.getByRole("combobox", { name: "Genre" })).toHaveValue("Science Fiction");
    expect(screen.getByRole("combobox", { name: "Rated at least (IMDb)" })).toHaveValue("7");
    expect(box).toHaveValue("");
    expect(router.state.location.search).toBe("?rating=7&genre=Science+Fiction");
    await waitFor(() =>
      expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", null, {
        min_rating: 7,
        genre: "Science Fiction",
      }),
    );
  });

  it("restores a search from the address, and a word search says why", async () => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, ready: 100 });
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "words" });
    renderAt("/library?q=ronin&media=movie");
    expect(await screen.findByRole("heading", { name: "Titles with those words" })).toBeInTheDocument();
    expect(await screen.findByText("Search by description starts once your titles are read.")).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveValue("ronin");
    expect(screen.getByRole("button", { name: "Films" })).toHaveAttribute("aria-pressed", "true");
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("ronin", "movie", {});
    expect(screen.queryByRole("heading", { name: /Titles named/ })).not.toBeInTheDocument();
  });

  it("offers the closest spellings of a mistyped title", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [HEAT], found: [], how: "description" });
    renderAt("/library?q=heatt");
    expect(await screen.findByRole("heading", { name: "Titles spelled like “heatt”" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Titles named/ })).not.toBeInTheDocument();
  });

  it("says when nothing matches, and offers no row", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [], how: "description" });
    renderAt("/library?q=zzz");
    expect(await screen.findByText("Nothing in your library matches.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make an AI row from this" })).not.toBeInTheDocument();
  });

  it("More like this shows the titles alike and leads back to the search", async () => {
    const router = renderAt("/library?q=heat");
    await userEvent.click((await screen.findAllByRole("button", { name: "More like this" }))[0]!);
    expect(await screen.findByRole("heading", { name: "Like Heat (1995)" })).toBeInTheDocument();
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 949, null, {});
    expect(router.state.location.search).toContain("like=movie-949");
    await userEvent.click(screen.getByRole("link", { name: "Back to your search" }));
    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
    expect(router.state.location.search).toBe("?q=heat");
  });

  it("keeps the box focused after a search, and words not searched yet when shows are picked", async () => {
    renderAt();
    const box = await screen.findByRole("searchbox", { name: "Title, person or description" });
    await userEvent.type(box, "heat{Enter}");
    await screen.findByText("Heat (1995)");
    expect(box).toHaveFocus();

    await userEvent.type(box, " and more");
    await userEvent.click(screen.getByRole("button", { name: "Shows" }));

    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("heat", "show", {}));
    expect(box).toHaveValue("heat and more");
  });

  it("More like this moves the keyboard to the new heading", async () => {
    renderAt("/library?q=heat");
    await screen.findByText("Heat (1995)");

    await userEvent.click(screen.getAllByRole("button", { name: "More like this" })[0]!);

    expect(await screen.findByRole("heading", { name: "Like Heat (1995)" })).toHaveFocus();
  });

  it("picking shows inside More like this keeps the title it is about", async () => {
    renderAt("/library?q=heat&like=movie-949&of=Heat+(1995)");
    await screen.findByRole("heading", { name: "Like Heat (1995)" });

    await userEvent.click(screen.getByRole("button", { name: "Shows" }));

    await waitFor(() => expect(api.getAlikeTitles).toHaveBeenLastCalledWith("movie", 949, "show", {}));
    expect(screen.getByRole("heading", { name: "Like Heat (1995)" })).toBeInTheDocument();
  });

  it("Make an AI row from this opens the editor with the words as the request", async () => {
    const router = renderAt("/library?q=slow+sad+films&media=movie");
    await userEvent.click(await screen.findByRole("button", { name: "Make an AI row from this" }));
    expect(await prompt()).toHaveValue("slow sad films, films only");
    expect(router.state.location.state).toEqual({ agent_prompt: "slow sad films, films only", media: "movie" });
  });

  it("passes the filters on to the AI row in words", async () => {
    const router = renderAt("/library?q=heists&genre=Crime&from=1995");
    await userEvent.click(await screen.findByRole("button", { name: "Make an AI row from this" }));
    expect(router.state.location.state).toEqual({ agent_prompt: "heists, released 1995 or later, Crime" });
  });

  it("a typed year replaces both ends of the stored range", async () => {
    const router = renderAt("/library?from=1980&to=1989");
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person or description" }), "after 2000{Enter}");
    expect(router.state.location.search).toBe("?from=2001");
  });

  it("a typed kind picks films or shows", async () => {
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person or description" }), "80s shows{Enter}");
    expect(router.state.location.search).toBe("?media=show&from=1980&to=1989");
  });

  it("searches with a filter and no words", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "filters" });
    const router = renderAt();

    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Rated at least (IMDb)" }), "7.5");

    expect(await screen.findByText("Ronin (1998)")).toBeInTheDocument();
    expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", null, { min_rating: 7.5 });
    expect(router.state.location.search).toBe("?rating=7.5");
    expect(screen.getByRole("button", { name: "Search" })).toBeEnabled();

    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(router.state.location.search).toBe("");
    expect(screen.queryByText("Ronin (1998)")).not.toBeInTheDocument();
  });

  it.each([
    [182, "The first 1 of 182 titles. Add a filter to narrow them down."],
    [1, "1 title"],
  ])("says how many titles fit the filters (%i)", async (total, words) => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "filters", total });
    renderAt("/library?rating=7");
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("keeps filters in the address across a new search", async () => {
    const router = renderAt("/library?genre=Crime&from=1995&sort=imdb");
    const box = await screen.findByRole("searchbox", { name: "Title, person or description" });

    await userEvent.type(box, "heat{Enter}");

    await waitFor(() =>
      expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("heat", null, {
        genre: "Crime",
        year_from: 1995,
        sort: "imdb",
      }),
    );
    expect(router.state.location.search).toBe("?genre=Crime&from=1995&sort=imdb&q=heat");
  });

  it("shows only the scores a title has", async () => {
    api.searchLibraryTitles.mockResolvedValue({
      named: [HEAT],
      close: [],
      found: [{ ...RONIN, imdb: null, rt_critic: null, rt_audience: 7, content_rating: "" }],
      how: "description",
    });
    renderAt("/library?q=heat");

    expect(
      await screen.findByText("Rated R, IMDb 8.3, Rotten Tomatoes 87% critics, 92% audience"),
    ).toBeInTheDocument();
    expect(screen.getByText("Rotten Tomatoes 70% audience")).toBeInTheDocument();
  });

  it("offers no Make an AI row without words", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "filters" });
    renderAt("/library?genre=Crime");

    expect(await screen.findByText("Ronin (1998)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make an AI row from this" })).not.toBeInTheDocument();
  });

  it("says when no IMDb scores have been read", async () => {
    api.getLibraryFilters.mockResolvedValue({ ...OPTIONS, rated: 0 });
    renderAt();

    expect(await screen.findByText("Shortlist hasn’t read any IMDb scores yet. Press Check now to read them.")).toBeInTheDocument();
  });
});
