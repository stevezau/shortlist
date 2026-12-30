import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AgentRun, AgentStatus, User } from "@/lib/types";
import { LibraryPage } from "@/pages/library";

const api = vi.hoisted(() => ({
  getLibraryStatus: vi.fn(),
  searchLibraryTitles: vi.fn(),
  getLibraryFilters: vi.fn(),
  getAgentStatus: vi.fn(),
  getUsers: vi.fn(),
  tryAgentRow: vi.fn(),
  getAgentRun: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...api, getSchedule: () => Promise.resolve({ jobs: [], rows: [] }) } };
});

const READY = {
  ai_ready: true,
  plan_ready: false,
  web_search_available: false,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: false,
} as AgentStatus;

const SARAH = { id: 3, username: "sarah", enabled: true } as User;
const OFF = { id: 4, username: "olduser", enabled: false } as User;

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

function renderAt(at: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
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

const box = () => screen.findByRole("searchbox", { name: "What are you looking for?" });
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const find = () => screen.getByRole("button", { name: "Find titles" });

beforeEach(() => {
  vi.resetAllMocks();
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
  api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [], how: "description" });
  api.getLibraryFilters.mockResolvedValue({ genres: ["Crime"], age_ratings: [], countries: [], year_min: 1990, year_max: 2026, rated: 1 });
  api.getAgentStatus.mockResolvedValue(READY);
  api.getUsers.mockResolvedValue([SARAH, OFF]);
  api.tryAgentRow.mockResolvedValue({ run_id: 5 });
  api.getAgentRun.mockResolvedValue(run());
});

describe("Let AI pick on the Library page", () => {
  it("asks for the words typed and shows the titles, with why each was picked", async () => {
    const router = renderAt("/library?tab=ai");
    await userEvent.type(await box(), "Films from 2024 to 2026");
    await userEvent.click(screen.getByRole("button", { name: "Films" }));
    await userEvent.click(find());

    expect(await screen.findByRole("heading", { name: "Clever Thrillers" })).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Titles" })).getByText("Tense and clever.")).toBeInTheDocument();
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({
      prompt: "Films from 2024 to 2026",
      scope: "everyone",
      media: "movie",
      user_id: null,
      tools: ["trending", "similar", "popular"],
    });
    expect(new URLSearchParams(router.state.location.search).get("ask")).toBe("Films from 2024 to 2026");
  });

  it("opens a look-up to the titles it found, and says how many are not named", async () => {
    renderAt("/library?tab=ai&run=5");
    await userEvent.click(await screen.findByText("How it got here"));
    await userEvent.click(await screen.findByText("42 titles"));

    expect(screen.getByText("Ronin (1998)")).toBeVisible();
    expect(screen.getByText("and 40 more")).toBeVisible();
  });

  it("picks for one person from what they watched, leaving those titles out", async () => {
    renderAt("/library?tab=ai");
    const who = await screen.findByRole("combobox", { name: "Pick for" });
    await screen.findByRole("option", { name: "sarah" });
    expect(screen.queryByRole("option", { name: "olduser" })).not.toBeInTheDocument();
    await userEvent.selectOptions(who, "sarah");
    expect(screen.getByText(/The AI reads what sarah watched and leaves those titles out/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Good titles they have probably missed" }));
    await userEvent.click(find());

    await waitFor(() => expect(api.tryAgentRow).toHaveBeenCalled());
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({
      prompt: "Good titles they have probably missed",
      scope: "person",
      user_id: 3,
      watched_pct: 0,
    });
  });

  it("keeps the request and the list after a reload, without asking the AI again", async () => {
    renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");

    expect(await screen.findByRole("heading", { name: "Clever Thrillers" })).toBeInTheDocument();
    expect(await box()).toHaveValue("Clever thrillers");
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("clears the list when it is for someone else", async () => {
    const router = renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");
    await screen.findByRole("heading", { name: "Clever Thrillers" });
    await screen.findByRole("option", { name: "sarah" });

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Pick for" }), "sarah");

    expect(screen.queryByRole("heading", { name: "Clever Thrillers" })).not.toBeInTheDocument();
    expect(router.state.location.search).toBe("?tab=ai&ask=Clever+thrillers&for=3");
  });

  it("makes a row for that person only", async () => {
    api.getAgentRun.mockResolvedValue(run({ user_id: 3 }));
    const router = renderAt("/library?tab=ai&ask=Clever+thrillers&for=3&media=movie&run=5");
    await screen.findByRole("option", { name: "sarah" });
    await userEvent.click(await screen.findByRole("button", { name: "Make an AI row from this" }));

    expect(await screen.findByText("The row editor")).toBeInTheDocument();
    expect(router.state.location.state).toMatchObject({
      agent_prompt: "Clever thrillers",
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
    api.getAgentRun.mockResolvedValue(run({ user_id: 3 }));
    renderAt("/library?tab=ai&ask=Clever+thrillers&for=3&run=5");

    expect(await screen.findByRole("heading", { name: "Clever Thrillers" })).toBeInTheDocument();
    expect(await screen.findByText(/The list of people failed\.|turned off or gone\. Choose who/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Pick for" })).not.toHaveDisplayValue("Anyone");
    expect(find()).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Make an AI row from this" })).not.toBeInTheDocument();
  });

  it("clears the list when films or shows is changed, so a row is never made for the other kind", async () => {
    const router = renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");
    await screen.findByRole("heading", { name: "Clever Thrillers" });

    await userEvent.click(screen.getByRole("button", { name: "Shows" }));

    expect(screen.queryByRole("heading", { name: "Clever Thrillers" })).not.toBeInTheDocument();
    expect(router.state.location.search).toBe("?tab=ai&ask=Clever+thrillers&media=show");
  });

  it("says when an answer is no longer kept, with nothing to retry", async () => {
    api.getAgentRun.mockRejectedValue(new ApiError(404, "No such run."));
    renderAt("/library?tab=ai&ask=Clever+thrillers&run=999");

    expect(await screen.findByText("That answer is no longer kept. Click Find titles to ask again.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(find()).toBeEnabled();
  });

  it("goes on showing a request that was running when the page was reloaded", async () => {
    api.getAgentRun.mockResolvedValue(run({ status: "running", picks: [], finished_at: null }));
    renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");

    expect(await screen.findByRole("heading", { name: "Looking for titles" })).toBeInTheDocument();
    expect(await screen.findByText("42 titles")).toBeInTheDocument();
    expect(find()).toBeDisabled();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("says why it could not start", async () => {
    api.tryAgentRow.mockRejectedValue(new ApiError(409, "Another try is still running. Wait for it to finish."));
    renderAt("/library?tab=ai&ask=Clever+thrillers");
    await press("Find titles");

    expect(await screen.findByText(/Another try is still running/)).toBeInTheDocument();
    expect(find()).toBeEnabled();
  });

  it("takes the place of the filters and results, and sends nothing until Find titles", async () => {
    renderAt("/library?q=heists");
    await press("Let AI pick");

    expect(await box()).toHaveValue("heists");
    expect(screen.queryByRole("button", { name: /^Filters/ })).not.toBeInTheDocument();
    expect(screen.queryByText("Nothing in your library matches.")).not.toBeInTheDocument();
    await userEvent.type(await box(), " gone wrong{Enter}");
    expect(api.tryAgentRow).not.toHaveBeenCalled();
    expect(find()).toBeEnabled();
  });

  it("offers examples for an empty box, and pressing one fills it", async () => {
    renderAt("/library");
    await press("Let AI pick");
    await press("Short, funny films for a weeknight");

    expect(await box()).toHaveValue("Short, funny films for a weeknight");
    expect(screen.queryByRole("list", { name: "Examples" })).not.toBeInTheDocument();
    expect(api.tryAgentRow).not.toHaveBeenCalled();
  });

  it("goes back to the search with the words kept", async () => {
    const router = renderAt("/library?tab=ai");
    await userEvent.type(await box(), "Quiet films for Sunday");
    await press("Back to search");

    expect(screen.getByRole("searchbox")).toHaveValue("Quiet films for Sunday");
    expect(screen.getByRole("searchbox")).toHaveFocus();
    expect(new URLSearchParams(router.state.location.search).has("tab")).toBe(false);
    await press("Let AI pick");
    expect(await box()).toHaveValue("Quiet films for Sunday");
  });

  it("holds the request again when Back returns to Let AI pick after a search", async () => {
    const router = renderAt("/library?tab=ai");
    await userEvent.type(await box(), "Quiet films for Sunday");
    await press("Search");
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).has("tab")).toBe(false));

    await act(() => router.navigate(-1));

    expect(await box()).toHaveValue("Quiet films for Sunday");
  });

  it("keeps the answer for the same words and drops it for others", async () => {
    const router = renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");
    await screen.findByRole("heading", { name: "Clever Thrillers" });
    await press("Back to search");
    await press("Let AI pick");
    expect(await screen.findByRole("heading", { name: "Clever Thrillers" })).toBeInTheDocument();

    await press("Back to search");
    await userEvent.clear(screen.getByRole("searchbox"));
    await userEvent.type(screen.getByRole("searchbox"), "Quiet films for Sunday");
    await press("Let AI pick");

    expect(screen.queryByRole("heading", { name: "Clever Thrillers" })).not.toBeInTheDocument();
    expect(new URLSearchParams(router.state.location.search).has("run")).toBe(false);
  });

  it("starts from what was searched for", async () => {
    renderAt("/library?q=heists&genre=Crime&from=1995&media=movie");
    await press("Let AI pick");

    expect(await box()).toHaveValue("heists, released 1995 or later, Crime");
    expect(screen.getByRole("button", { name: "Films" })).toHaveAttribute("aria-pressed", "true");
    expect(api.tryAgentRow).not.toHaveBeenCalled();

    await press("Back to search");
    const search = screen.getByRole("searchbox");
    expect(search).toHaveValue("heists");

    // Untouched, it follows the next search.
    await userEvent.clear(search);
    await userEvent.type(search, "comedies{Enter}");
    await press("Let AI pick");
    expect(await box()).toHaveValue("comedies, released 1995 or later, Crime");
  });

  it("is offered when a search finds nothing", async () => {
    renderAt("/library?q=slow+sad+heists");
    await userEvent.click(await screen.findByRole("link", { name: "Let AI look for it" }));

    expect(await box()).toHaveValue("slow sad heists");
  });

  it("keeps the answer already made for the same words when a search finds nothing", async () => {
    renderAt("/library?q=slow+sad+heists&ask=slow+sad+heists&run=5");
    await userEvent.click(await screen.findByRole("link", { name: "Let AI look for it" }));

    expect(await screen.findByRole("heading", { name: "Clever Thrillers" })).toBeInTheDocument();
  });

  it("is not offered after an empty search with no AI connected", async () => {
    api.getAgentStatus.mockResolvedValue({ ...READY, ai_ready: false });
    renderAt("/library?q=slow+sad+heists");

    expect(await screen.findByText("Nothing in your library matches.")).toBeInTheDocument();
    await waitFor(() => expect(api.getAgentStatus).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: "Let AI look for it" })).not.toBeInTheDocument();
  });

  it("says how to connect an AI when there is none", async () => {
    api.getAgentStatus.mockResolvedValue({ ...READY, ai_ready: false });
    renderAt("/library?tab=ai");

    expect(await screen.findByText("Connect an AI to use this")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Settings" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Find titles" })).not.toBeInTheDocument();
  });

  it("says an AI plan can't pick for one person", async () => {
    api.getAgentStatus.mockResolvedValue({ ...READY, ai_ready: false, plan_ready: true });
    renderAt("/library?tab=ai&ask=Clever+thrillers");
    expect(await screen.findByText(/It uses your AI plan/)).toBeInTheDocument();
    expect(find()).toBeEnabled();
    await screen.findByRole("option", { name: "sarah" });

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Pick for" }), "sarah");

    expect(screen.getByText(/Picking for one person needs an API key/)).toBeInTheDocument();
    expect(find()).toBeDisabled();
  });

  it("says what is missing when the request is too short to use", async () => {
    renderAt("/library?tab=ai");
    await userEvent.type(await box(), "funny");

    expect(screen.getByText("Say a little more, such as a mood, a genre or a year.")).toBeInTheDocument();
    expect(find()).toBeDisabled();
  });

  it("says to narrow the request when the AI ran out of room, and still shows what it looked up", async () => {
    api.getAgentRun.mockResolvedValue(run({ status: "capped", picks: [], error: "Used all its tokens." }));
    renderAt("/library?tab=ai&run=5");

    expect(await screen.findByRole("alert")).toHaveTextContent("Ask for something narrower.");
    expect(screen.getByText("42 titles")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make an AI row from this" })).not.toBeInTheDocument();
  });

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
    renderAt("/library?tab=ai&ask=Clever+thrillers&run=5");

    const doing = await screen.findByRole("region", { name: "Looking for titles" });
    expect(await within(doing).findByText("Searched your library")).toBeInTheDocument();
    expect(within(doing).getByText("Clever thrillers")).toBeInTheDocument();
    expect(within(doing).getByText("Comedy")).toBeInTheDocument();
    expect(within(doing).getByText("up to 100 minutes")).toBeInTheDocument();
    expect(within(doing).getByText("25 titles")).toBeInTheDocument();
    expect(doing.querySelectorAll("img")).toHaveLength(6);
    expect(within(doing).getByText("+19")).toBeInTheDocument();
    expect(within(doing).getByText("Choosing from 41 titles")).toBeInTheDocument();
    expect(within(doing).getByText(/, 1 look-up$/)).toBeInTheDocument();
  });

  it("puts the list first and folds the look-ups away, without the step that hands the list over", async () => {
    renderAt("/library?tab=ai&run=5");

    const summary = await screen.findByText("How it got here");
    expect(summary.closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText("1 look-up")).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Titles" });
    expect(list.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows a run from before the parts of a request were kept", async () => {
    renderAt("/library?tab=ai&run=5");
    await userEvent.click(await screen.findByText("How it got here"));

    expect(screen.getByText("from 2024 to 2026")).toBeVisible();
  });
});
