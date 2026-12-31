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
  minutes: 170,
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
const filtersButton = () => screen.getByRole("button", { name: /^Filters/ });
async function openFilters() {
  const button = await screen.findByRole("button", { name: /^Filters/ });
  if (button.getAttribute("aria-expanded") === "false") await userEvent.click(button);
}
/** The searches made for the person, without the one that picks a title for the "like" example. */
const searches = () => api.searchLibraryTitles.mock.calls.filter(([, , filters]) => filters.year_from !== 1850);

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
  it("says what the library holds and when it was checked, and nothing more when all is well", async () => {
    renderAt();
    expect(await screen.findByText(/^11,204 films and 3,868 shows\. Checked .+ at .+\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/search by description/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Plex isn’t sending changes/)).not.toBeInTheDocument();
  });

  it.each([
    [{ ready: 9120, reading: true }, "Reading what they are about: 9,120 of 15,072 done."],
    [{ ready: 9120 }, "9,120 of 15,072 titles are ready to search by description. Press Check now to read the rest."],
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
  });

  it("with a problem doesn’t also ask for a check that can’t help", async () => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, ready: 9120, problem: "The model is missing." });
    renderAt();
    expect(await screen.findByRole("alert")).toHaveTextContent("The model is missing.");
    expect(screen.queryByText(/Press Check now/)).not.toBeInTheDocument();
  });

  it("offers a retry when the status can’t be read", async () => {
    api.getLibraryStatus.mockRejectedValue(new Error("down"));
    renderAt();
    await userEvent.click(await screen.findByRole("button", { name: /try again|retry/i }));
    expect(api.getLibraryStatus.mock.calls.length).toBeGreaterThan(1);
    expect(screen.getByRole("heading", { name: "Library" })).toBeInTheDocument();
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
    await openFilters();
    expect(await screen.findByRole("option", { name: "Western" })).toBeInTheDocument();
  });

  it("says nothing leaves the server and links to how search works", async () => {
    renderAt();
    expect(await screen.findByText(/Nothing leaves your server\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "How search works" })).toHaveAttribute(
      "href",
      "https://shortlistapp.dev/guides/title-sources/#search-your-library",
    );
  });
});

describe("LibraryPage: examples", () => {
  const BY_DESCRIPTION = "people stranded in space";

  it("one press searches, and the examples make way for the results", async () => {
    const router = renderAt();
    await userEvent.click(await screen.findByRole("button", { name: "Tom Hanks" }));
    expect(await screen.findByRole("heading", { name: "Closest matches" })).toBeInTheDocument();
    expect(router.state.location.search).toBe("?q=Tom+Hanks");
    expect(screen.getByRole("searchbox")).toHaveValue("Tom Hanks");
    expect(screen.queryByText(/Try one of these/)).not.toBeInTheDocument();
  });

  it("searches only films or shows when that was picked first", async () => {
    const router = renderAt();
    await userEvent.click(await screen.findByRole("button", { name: "Shows" }));
    await userEvent.click(await screen.findByRole("button", { name: "Tom Hanks" }));
    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("Tom Hanks", "show", {}));
    expect(router.state.location.search).toBe("?media=show&q=Tom+Hanks");
    expect(screen.getByRole("button", { name: "Shows" })).toHaveAttribute("aria-pressed", "true");
  });

  it.each([
    ["is ready", {}, true],
    ["is off", { enabled: false }, false],
    ["has read nothing yet", { ready: 0 }, false],
  ])("offers a description when search by description %s: %o", async (_, patch, offered) => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, ...patch });
    renderAt();
    expect(await screen.findByRole("button", { name: "Tom Hanks" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: BY_DESCRIPTION }) !== null).toBe(offered);
  });

  it("offers none before the libraries are read", async () => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, titles: 0, films: 0, ready: 0, checked_at: null });
    renderAt();
    expect(await screen.findByText("Shortlist hasn’t read your libraries yet.")).toBeInTheDocument();
    expect(screen.queryByText(/Try one of these/)).not.toBeInTheDocument();
  });
});

describe("LibraryPage: search", () => {
  it("searches from the box, puts it in the address and heads the two lists", async () => {
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person, genre or description" }), "heat{Enter}");
    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Closest matches" })).toBeInTheDocument();
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("heat", null, {});
    expect(router.state.location.search).toBe("?q=heat");
  });

  it("turns typed words into filters, keeps the words in the box and tags what they were read as", async () => {
    api.getLibraryFilters.mockResolvedValue({ ...OPTIONS, genres: ["Drama", "Science Fiction"] });
    const router = renderAt();
    await openFilters();
    await screen.findByRole("option", { name: "Science Fiction" });
    const box = screen.getByRole("searchbox", { name: "Title, person, genre or description" });

    await userEvent.type(box, "sci-fi with rating above 7{Enter}");

    expect(screen.getByRole("combobox", { name: "Genre" })).toHaveValue("Science Fiction");
    expect(screen.getByRole("combobox", { name: "Rated at least (IMDb)" })).toHaveValue("7");
    expect(box).toHaveValue("sci-fi with rating above 7");
    expect(screen.getByRole("list", { name: "What this search was read as" })).toHaveTextContent(
      "Science FictionIMDb 7 or higher",
    );
    expect(router.state.location.search).toBe("?say=sci-fi+with+rating+above+7&rating=7&genre=Science+Fiction");
    await waitFor(() =>
      expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", null, {
        min_rating: 7,
        genre: "Science Fiction",
      }),
    );
  });

  it("a search typed before the genres have arrived waits for them, then sets the genre", async () => {
    let arrive = (_: LibraryFilterOptions) => {};
    api.getLibraryFilters.mockReturnValue(new Promise<LibraryFilterOptions>((resolve) => (arrive = resolve)));
    const router = renderAt();
    const box = await screen.findByRole("searchbox", { name: "Title, person, genre or description" });
    await screen.findByText(/Checked/);
    expect(screen.queryByText(/Try one of these/)).not.toBeInTheDocument();

    await userEvent.type(box, "dramas under 90 minutes{Enter}");
    expect(screen.getByRole("button", { name: "Search" })).toBeDisabled();
    expect(router.state.location.search).toBe("");
    expect(api.searchLibraryTitles).not.toHaveBeenCalled();

    arrive(OPTIONS);
    await waitFor(() => expect(router.state.location.search).toBe("?say=dramas+under+90+minutes&genre=Drama&length=90"));
    expect(box).toHaveValue("dramas under 90 minutes");
    await waitFor(() => expect(searches()).toEqual([["", null, { genre: "Drama", max_minutes: 90 }]]));
    expect(screen.getByRole("button", { name: "Search" })).toBeEnabled();
  });

  it("a waiting search is dropped when More like this is opened", async () => {
    let arrive = (_: LibraryFilterOptions) => {};
    api.getLibraryFilters.mockReturnValue(new Promise<LibraryFilterOptions>((resolve) => (arrive = resolve)));
    const router = renderAt("/library?q=heat");
    await screen.findByRole("heading", { name: "Closest matches" });
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await userEvent.click(screen.getAllByRole("button", { name: /More like/ })[0]!);
    const opened = router.state.location.search;
    expect(opened).toContain("like=");

    arrive(OPTIONS);
    await openFilters();
    await screen.findByRole("option", { name: "Drama" });
    expect(screen.getByRole("button", { name: "Search" })).toBeEnabled();
    expect(router.state.location.search).toBe(opened);
  });

  it("while the lists for only films load, the menus and examples stay and a search waits", async () => {
    let arrive = (_: LibraryFilterOptions) => {};
    const router = renderAt();
    await openFilters();
    await screen.findByRole("option", { name: "Drama" });
    api.getLibraryFilters.mockReturnValue(new Promise<LibraryFilterOptions>((resolve) => (arrive = resolve)));
    await userEvent.click(screen.getByRole("button", { name: "Films" }));
    expect(api.getLibraryFilters).toHaveBeenLastCalledWith("movie");
    expect(screen.getByRole("option", { name: "Drama" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Tom Hanks" })).toBeDisabled();

    // "Westerns" is only in the films' own list, so a search read against the old one would miss it.
    await userEvent.type(screen.getByRole("searchbox"), "westerns{Enter}");
    expect(router.state.location.search).toBe("?media=movie");
    arrive({ ...OPTIONS, genres: ["Western"] });
    await waitFor(() => expect(router.state.location.search).toBe("?media=movie&say=westerns&genre=Western"));
  });

  it("still searches by words when the genres can’t be read", async () => {
    api.getLibraryFilters.mockRejectedValue(new Error("down"));
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person, genre or description" }), "heat{Enter}");
    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
    expect(router.state.location.search).toBe("?q=heat");
  });

  it("Search with nothing to search for puts the cursor in the box", async () => {
    const router = renderAt();
    await userEvent.click(await screen.findByRole("button", { name: "Search" }));
    expect(screen.getByRole("searchbox")).toHaveFocus();
    expect(router.state.location.search).toBe("");
    expect(searches()).toEqual([]);
  });

  describe("filters set by typed words", () => {
    const typing = async (words: string) => {
      const box = await screen.findByRole("searchbox", { name: "Title, person, genre or description" });
      await openFilters();
      await screen.findByRole("option", { name: "Crime" });
      await userEvent.clear(box);
      await userEvent.type(box, `${words}{Enter}`);
    };

    it("go when the next search is typed", async () => {
      const router = renderAt();
      await typing("crime rated above 7");
      expect(router.state.location.search).toBe("?say=crime+rated+above+7&rating=7&genre=Crime");
      await typing("heat");
      expect(router.state.location.search).toBe("?q=heat");
    });

    it("leave the ones picked from a menu, even over a typed one", async () => {
      const router = renderAt("/library?age=R");
      await typing("crime rated above 7");
      await userEvent.selectOptions(screen.getByRole("combobox", { name: "Genre" }), "Drama");
      await typing("heat");
      expect(router.state.location.search).toBe("?age=R&genre=Drama&q=heat");
    });

    it("stay when the same words are searched again, less one that was taken off", async () => {
      const router = renderAt();
      await typing("crime rated above 7");
      await userEvent.click(screen.getByRole("button", { name: "Take off IMDb 7 or higher" }));
      expect(router.state.location.search).toBe("?say=crime+rated+above+7&genre=Crime");
      expect(screen.getByRole("searchbox")).toHaveValue("crime rated above 7");
      expect(screen.getByRole("searchbox")).toHaveFocus();
      await userEvent.click(screen.getByRole("button", { name: "Search" }));
      expect(router.state.location.search).toBe("?say=crime+rated+above+7&genre=Crime");
      await typing("heat");
      expect(router.state.location.search).toBe("?q=heat");
    });

    it("go when the box is emptied and searched, leaving the ones picked", async () => {
      const router = renderAt("/library?age=R");
      await typing("crime rated above 7");
      await userEvent.clear(screen.getByRole("searchbox"));
      await userEvent.click(screen.getByRole("button", { name: "Search" }));
      expect(router.state.location.search).toBe("?age=R");
    });

    it("empty the box once the last of them is taken off", async () => {
      const router = renderAt();
      await typing("films from 2001 to 2005");
      expect(router.state.location.search).toBe("?say=films+from+2001+to+2005&media=movie&from=2001&to=2005");
      await userEvent.click(screen.getByRole("button", { name: "Take off Films" }));
      await userEvent.click(screen.getByRole("button", { name: "Take off 2001 to 2005" }));
      expect(router.state.location.search).toBe("");
      expect(screen.getByRole("searchbox")).toHaveValue("");
    });

    it("go after a look at More like this too", async () => {
      const router = renderAt();
      await typing("heists rated above 7");
      await userEvent.click((await screen.findAllByRole("button", { name: "More like this" }))[0]!);
      await userEvent.click(await screen.findByRole("link", { name: "Back to your search" }));
      await typing("heat");
      expect(router.state.location.search).toBe("?q=heat");
    });

    it("include films or shows, which goes back to both", async () => {
      const router = renderAt();
      await typing("80s shows");
      expect(router.state.location.search).toBe("?say=80s+shows&media=show&from=1980&to=1989");
      await typing("heat");
      expect(router.state.location.search).toBe("?q=heat");
    });

    it.each([
      ["typed", "/library", ""],
      ["picked", "/library?media=show", "?media=show"],
    ])("go with Clear filters, and so does films or shows only when it was typed (%s)", async (_how, at, left) => {
      const router = renderAt(at);
      await typing(left ? "from the 80s" : "80s shows");
      await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
      expect(router.state.location.search).toBe(left);
      expect(screen.getByRole("searchbox")).toHaveValue("");
    });

    it("keep films or shows when it was picked", async () => {
      const router = renderAt("/library?media=show");
      await typing("crime rated above 7");
      await typing("heat");
      expect(router.state.location.search).toBe("?media=show&q=heat");
    });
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
    const box = await screen.findByRole("searchbox", { name: "Title, person, genre or description" });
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
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person, genre or description" }), "after 2000{Enter}");
    expect(router.state.location.search).toBe("?say=after+2000&from=2001");
  });

  it("a typed kind picks films or shows", async () => {
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person, genre or description" }), "80s shows{Enter}");
    expect(router.state.location.search).toBe("?say=80s+shows&media=show&from=1980&to=1989");
  });

  it("searches with a filter and no words", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "filters" });
    const router = renderAt();

    await openFilters();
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
    const box = await screen.findByRole("searchbox", { name: "Title, person, genre or description" });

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

  it("says what a filter is even when the library has no such choice", async () => {
    renderAt("/library?rating=7.2&from=1980&to=1989&age=15&length=100");
    await openFilters();
    expect(await screen.findByRole("option", { name: "IMDb 7.2+", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "From 1980", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "To 1989", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Rated 15", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Up to 100 min", selected: true })).toBeInTheDocument();
  });

  it("a typed length sets the length menu, which can then be changed", async () => {
    const router = renderAt();
    const box = await screen.findByRole("searchbox", { name: "Title, person, genre or description" });

    await userEvent.type(box, "films under 90 minutes{Enter}");
    expect(router.state.location.search).toBe("?say=films+under+90+minutes&media=movie&length=90");
    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", "movie", { max_minutes: 90 }));

    await openFilters();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Film length" }), "Up to 120 min");
    expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", "movie", { max_minutes: 120 });
  });

  it.each(["0", "601", "90.5", "short"])("ignores a length of %s in the address", async (length) => {
    renderAt(`/library?genre=Crime&length=${length}`);
    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("", null, { genre: "Crime" }));
  });

  it("shows only the facts a title has", async () => {
    api.searchLibraryTitles.mockResolvedValue({
      named: [HEAT],
      close: [],
      found: [
        { ...RONIN, imdb: null, rt_critic: null, rt_audience: 7, content_rating: "", minutes: null },
        { ...RONIN, media: "show", title: "Kin", imdb: null, rt_critic: null, rt_audience: null, minutes: 45 },
      ],
      how: "description",
    });
    renderAt("/library?q=heat");

    expect(
      await screen.findByText("170 min, Rated R, IMDb 8.3, Rotten Tomatoes 87% critics, 92% audience"),
    ).toBeInTheDocument();
    expect(screen.getByText("Rotten Tomatoes 70% audience")).toBeInTheDocument();
    expect(screen.getByText("45 min per episode, Rated R")).toBeInTheDocument();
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

describe("LibraryPage: like and without", () => {
  const READ: LibraryFound = {
    named: [],
    close: [],
    found: [RONIN],
    how: "alike",
    understood: {
      words: "",
      parts: [
        { kind: "like", name: "Heat", rest: "without Inception" },
        { kind: "without", name: "Inception", rest: "like Heat" },
      ],
    },
  };

  it("shows what the search was read as, and searches again without a part that is taken off", async () => {
    api.searchLibraryTitles.mockResolvedValue(READ);
    const router = renderAt("/library?q=like+heat+but+not+inception");
    const parts = await screen.findByRole("list", { name: "What this search was read as" });
    expect(parts).toHaveTextContent("Like HeatWithout Inception");

    await userEvent.click(screen.getByRole("button", { name: "Take off Without Inception" }));

    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("like Heat", null, {}));
    expect(new URLSearchParams(router.state.location.search).get("q")).toBe("like Heat");
    expect(screen.getByRole("searchbox")).toHaveFocus();
    expect(screen.getByRole("searchbox")).toHaveValue("like heat but not inception");
  });

  it("taking off the last part empties the search", async () => {
    api.searchLibraryTitles.mockResolvedValue({
      ...READ,
      understood: { words: "", parts: [{ kind: "without", name: "Heat", rest: "" }] },
    });
    const router = renderAt("/library?q=not+heat");
    await userEvent.click(await screen.findByRole("button", { name: "Take off Without Heat" }));

    expect(router.state.location.search).toBe("");
    expect(screen.queryByText("Ronin (1998)")).not.toBeInTheDocument();
  });

  it("heads the names with the words that were left to search for", async () => {
    api.searchLibraryTitles.mockResolvedValue({
      ...FOUND,
      understood: { words: "heat", parts: [{ kind: "without", name: "Ronin", rest: "heat" }] },
    });
    renderAt("/library?q=heat,+without+ronin");

    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
  });
});

describe("LibraryPage: the box", () => {
  it("has no tabs, and keeps the filters behind a button", async () => {
    renderAt();
    await screen.findByText(/Checked/);

    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(filtersButton()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("combobox", { name: "Genre" })).not.toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Sort by" })).toBeInTheDocument();

    await userEvent.click(filtersButton());
    expect(filtersButton()).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("combobox", { name: "Genre" })).toBeInTheDocument();
  });

  it("tags the filters an address already has and counts them, with the menus closed", async () => {
    const router = renderAt("/library?genre=Crime&from=1995&sort=imdb&media=show");
    expect(await screen.findByRole("list", { name: "What this search was read as" })).toHaveTextContent(
      /^Crime1995 or later$/,
    );
    expect(filtersButton()).toHaveTextContent("Filters (2)");
    expect(screen.queryByRole("combobox", { name: "Genre" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));

    expect(router.state.location.search).toBe("?media=show");
    expect(filtersButton()).toHaveTextContent(/^Filters$/);
  });

  it("offers to search for one like a title the library holds", async () => {
    const router = renderAt();
    await userEvent.click(await screen.findByRole("button", { name: "like Ronin" }));

    expect(router.state.location.search).toBe("?q=like+Ronin");
  });

  it("lists the titles like one typed by its name, between the name and the closest matches", async () => {
    const collateral = { ...HEAT, tmdb_id: 1538, title: "Collateral", year: 2004 };
    api.searchLibraryTitles.mockResolvedValue({
      ...FOUND,
      alike: [collateral],
      alike_to: { title: "Heat", year: 1995 },
    });
    renderAt("/library?q=Heat");

    await screen.findByRole("heading", { name: "Titles like Heat (1995)" });
    expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual(
      expect.arrayContaining(["Titles named “Heat”", "Titles like Heat (1995)", "Closest matches"]),
    );
    const order = screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
    expect(order.indexOf("Titles named “Heat”")).toBeLessThan(order.indexOf("Titles like Heat (1995)"));
    expect(order.indexOf("Titles like Heat (1995)")).toBeLessThan(order.indexOf("Closest matches"));
    expect(screen.getByText("Collateral (2004)")).toBeInTheDocument();
  });
});

describe("LibraryPage: old Similar titles addresses", () => {
  it("searches for the name that was typed there", async () => {
    const router = renderAt("/library?tab=similar&title=Heat&media=movie");

    await waitFor(() => expect(router.state.location.search).toBe("?media=movie&q=Heat"));
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("Heat", "movie", {});
  });

  it("shows the titles like the one that was picked there", async () => {
    const router = renderAt("/library?tab=similar&title=Heat&to=movie-949&as=Heat+%281995%29");

    expect(await screen.findByRole("heading", { name: "Like Heat (1995)" })).toBeInTheDocument();
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 949, null, {});
    expect(router.state.location.search).toBe("?like=movie-949&of=Heat+%281995%29");
  });

  it("searches for the name when the pick in the address can’t be read, and opens plainly with neither", async () => {
    const unread = renderAt("/library?tab=similar&title=Heat&to=nonsense");
    await waitFor(() => expect(unread.state.location.search).toBe("?q=Heat"));

    const bare = renderAt("/library?tab=similar");
    await waitFor(() => expect(bare.state.location.search).toBe(""));
  });
});

describe("What is this page?", () => {
  beforeEach(() => localStorage.clear());

  it("goes when it was read, stays gone, and hands the keyboard to the box", async () => {
    renderAt();
    await userEvent.click(screen.getByRole("button", { name: "Got it" }));

    expect(screen.queryByRole("heading", { name: "What is this page?" })).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveFocus();

    renderAt();
    expect(screen.queryByRole("heading", { name: "What is this page?" })).not.toBeInTheDocument();
  });
});
