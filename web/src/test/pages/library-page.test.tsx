import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { AgentRun, LibraryFound, LibraryStatus } from "@/lib/types";
import { LibraryPage } from "@/pages/library";
import { RowEditPage } from "@/pages/row-edit";

const api = vi.hoisted(() => ({
  getLibraryStatus: vi.fn(),
  searchLibraryTitles: vi.fn(),
  getAlikeTitles: vi.fn(),
  runJob: vi.fn(),
  getAgentStatus: vi.fn(),
  tryAgentRow: vi.fn(),
  getAgentRun: vi.fn(),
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

const RUN: AgentRun = {
  id: 5,
  collection_id: null,
  user_id: null,
  person: null,
  status: "ok",
  cause: "try",
  name: "Heist night",
  idea: "",
  picks: [{ tmdb_id: 949, media: "movie", title: "Heat", year: 1995, reason: "A careful heist", rating_key: 12 }],
  missing: [],
  steps: [],
  tokens: 1000,
  error: null,
  started_at: "2026-12-26T10:00:00Z",
  finished_at: "2026-12-26T10:00:24Z",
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

  it("a finished check frees the button and lets an AI row be tried", async () => {
    api.runJob.mockResolvedValue({ id: 1, status: "queued" });
    api.getAgentStatus.mockResolvedValue({ ...AGENT, library_indexed: false });
    renderAt("/library?tab=try");
    const tryIt = await screen.findByRole("button", { name: "Try it" });
    expect(tryIt).toBeDisabled();
    const button = await screen.findByRole("button", { name: "Check now" });

    await userEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, checked_at: "2026-12-27T05:00:00Z" });
    api.getAgentStatus.mockResolvedValue(AGENT);

    await waitFor(() => expect(button).toBeEnabled(), { timeout: 8000 });
    await waitFor(() => expect(screen.getByRole("button", { name: "Try it" })).toBeEnabled());
  });
});

describe("LibraryPage: search", () => {
  it("searches from the box, puts it in the address and heads the two lists", async () => {
    const router = renderAt();
    await userEvent.type(await screen.findByRole("searchbox", { name: "Title, person or description" }), "heat{Enter}");
    expect(await screen.findByRole("heading", { name: "Titles named “heat”" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Closest matches" })).toBeInTheDocument();
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("heat", null);
    expect(router.state.location.search).toBe("?q=heat");
  });

  it("restores a search from the address, and a word search says why", async () => {
    api.getLibraryStatus.mockResolvedValue({ ...STATUS, ready: 100 });
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "words" });
    renderAt("/library?q=ronin&media=movie");
    expect(await screen.findByRole("heading", { name: "Titles with those words" })).toBeInTheDocument();
    expect(await screen.findByText("Search by description starts once your titles are read.")).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveValue("ronin");
    expect(screen.getByRole("button", { name: "Films" })).toHaveAttribute("aria-pressed", "true");
    expect(api.searchLibraryTitles).toHaveBeenCalledWith("ronin", "movie");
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
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 949, null);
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

    await waitFor(() => expect(api.searchLibraryTitles).toHaveBeenLastCalledWith("heat", "show"));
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

    await waitFor(() => expect(api.getAlikeTitles).toHaveBeenLastCalledWith("movie", 949, "show"));
    expect(screen.getByRole("heading", { name: "Like Heat (1995)" })).toBeInTheDocument();
  });

  it("Make an AI row from this opens the editor with the words as the request", async () => {
    const router = renderAt("/library?q=slow+sad+films&media=movie");
    await userEvent.click(await screen.findByRole("button", { name: "Make an AI row from this" }));
    expect(await prompt()).toHaveValue("slow sad films");
    expect(router.state.location.state).toEqual({ agent_prompt: "slow sad films", media: "movie" });
  });
});

describe("LibraryPage: try an AI row", () => {
  it("tries the template's request and saves it as a row with what was typed", async () => {
    api.tryAgentRow.mockResolvedValue({ run_id: 5 });
    api.getAgentRun.mockResolvedValue(RUN);
    const router = renderAt("/library?tab=try");
    const box = await prompt();
    await userEvent.clear(box);
    await userEvent.type(box, "Careful heist films");
    await userEvent.click(screen.getByRole("button", { name: "Shows" }));
    expect(screen.queryByRole("button", { name: "Save as a row" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try it" }));
    expect(await screen.findByText("A careful heist")).toBeInTheDocument();
    expect(api.tryAgentRow).toHaveBeenCalledWith(
      expect.objectContaining({ prompt: "Careful heist films", media: "show", scope: "everyone", size: 15 }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Save as a row" }));
    expect(await prompt()).toHaveValue("Careful heist films");
    expect(router.state.location.state).toMatchObject({ media: "show", agent_scope: "everyone", size: 15 });
  });

  it("with no AI provider says to add one", async () => {
    api.getAgentStatus.mockResolvedValue({ ...AGENT, ai_ready: false });
    renderAt("/library?tab=try");
    expect(await screen.findByText(/Add an AI provider first\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings, Connections, AI provider" })).toHaveAttribute(
      "href",
      "/settings#connection-llm",
    );
    expect(screen.queryByRole("button", { name: "Try it" })).not.toBeInTheDocument();
  });
});
