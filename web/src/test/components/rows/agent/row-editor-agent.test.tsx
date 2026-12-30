import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { toInput } from "@/lib/rows/collections";
import { findRowTemplate } from "@/lib/rows/row-templates";
import type { AgentRun, Collection, User } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";
import { renderRowEditor } from "@/test/support/render-row-editor";
import { saveRow } from "@/test/support/save-row";

const api = vi.hoisted(() => ({
  createCollection: vi.fn(),
  updateCollection: vi.fn(),
  getAgentStatus: vi.fn(),
  tryAgentRow: vi.fn(),
  getAgentRun: vi.fn(),
  getAgentRuns: vi.fn(),
  makeAgentList: vi.fn(),
  addAgentChange: vi.fn(),
  removeAgentChange: vi.fn(),
  getAgentInstructions: vi.fn(),
  getCollectionEffectiveness: vi.fn(),
  getRowRefreshes: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...api,
      getSettings: () => Promise.resolve({ "llm_web.search_provider": "exa" }),
      listCollections: () => Promise.resolve([]),
      getLibraries: () => Promise.resolve([]),
      getSeasons: () => Promise.resolve([]),
      getSeasonPresets: () => Promise.resolve([]),
      getImageProvider: () => Promise.resolve({ capable: false, provider: "", reason: "" }),
      getSchedule: () => Promise.reject(new Error("no schedule")),
      getPrivacyStatus: () => Promise.reject(new Error("no privacy read")),
    },
  };
});

const USERS = [1, 2].map(
  (id) =>
    ({
      id,
      username: id === 1 ? "sarah" : "mike",
      display_name: "",
      slug: id === 1 ? "sarah" : "mike",
      user_type: "shared",
      enabled: true,
      prefs: {},
    }) as unknown as User,
);

const STATUS = {
  ai_ready: true,
  web_search_available: true,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: true,
};

function run(patch: Partial<AgentRun> = {}): AgentRun {
  return {
    id: 5,
    collection_id: null,
    user_id: null,
    person: null,
    status: "ok",
    cause: "try",
    name: "Back in the ring",
    idea: "A new boxing film is out.",
    picks: [{ tmdb_id: 1, media: "movie", title: "Rocky", year: 1976, reason: "The film it is about", rating_key: 11 }],
    missing: [],
    steps: [
      { tool: "search_library", asked: "boxing", found: 14 },
      { tool: "trending", asked: "movies this week", found: 11 },
      { tool: "web_search", asked: "rocky news", found: 5 },
    ],
    tokens: 78000,
    error: null,
    started_at: "2026-12-26T10:00:00Z",
    finished_at: "2026-12-26T10:00:24Z",
    ...patch,
  };
}

const SAVED = (patch: Partial<Collection> = {}) =>
  fullCollection({
    name: "✨ {theme}",
    name_template: "✨ {theme}",
    theme_mode: "agent",
    agent_prompt: "What people are talking about this week",
    agent_scope: "everyone",
    agent_tools: ["trending"],
    build: "shared",
    theme_id: 7,
    ...patch,
  });

const open = (collection: Collection | null) =>
  renderRowEditor({
    collection,
    template: collection ? null : (findRowTemplate("ai-agent") ?? null),
    users: USERS,
  });

const tryButton = async () =>
  within(await screen.findByRole("region", { name: "Try it" })).getByRole("button", { name: /^Try (it|again)$/ });

beforeEach(() => {
  vi.resetAllMocks();
  api.getCollectionEffectiveness.mockRejectedValue(new Error("no history"));
  api.getRowRefreshes.mockResolvedValue({ refreshes: [] });
  api.getAgentStatus.mockResolvedValue(STATUS);
  api.getAgentRuns.mockResolvedValue({ runs: [] });
  api.tryAgentRow.mockResolvedValue({ run_id: 5 });
  api.getAgentRun.mockResolvedValue(run());
  api.createCollection.mockImplementation((body) => Promise.resolve(fullCollection(body)));
  api.updateCollection.mockImplementation((_id, body) => Promise.resolve(fullCollection(body)));
});

afterEach(cleanup);

describe("RowEditor: an AI agent row", () => {
  it("shows what to do, who for, how often and what it can look at, and no kind picker", async () => {
    open(null);
    expect(await screen.findByLabelText("What should this row do?")).toHaveValue(
      "Films and shows people are talking about right now that we already have.",
    );
    expect(screen.getByRole("button", { name: "Same list for everyone" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("spinbutton", { name: "New list every" })).toHaveValue(7);
    expect(screen.getByRole("switch", { name: "Trending charts" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Web search" })).not.toBeChecked();
    expect(screen.getByText("Uses your Exa search from Settings.")).toBeInTheDocument();
    expect(screen.queryByText(/Kind of row:/)).not.toBeInTheDocument();
    expect(screen.getByText(/These apply from the next list/)).toBeInTheDocument();
    expect(screen.getByLabelText("Longest it can run (minutes)")).toBeInTheDocument();
  });

  it("offers newer titles and lowest rating on a shared agent row", async () => {
    open(SAVED({ min_rating: 6.5, recency: 0.5 }));
    expect(await screen.findByLabelText("Lowest rating (out of 10)")).toHaveValue(6.5);
    expect(screen.getByText("Recent releases")).toBeInTheDocument();

    await userEvent.click(await tryButton());
    await waitFor(() => expect(api.tryAgentRow).toHaveBeenCalled());
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({ min_rating: 6.5, recency: 0.5 });
  });

  it("draws no divider above the libraries, which open the rules", async () => {
    open(SAVED());
    await screen.findByLabelText("What should this row do?");
    const libraries = document.querySelector('[data-setting="libraries"]')!;
    expect(libraries).not.toHaveClass("border-t");
    expect(libraries.firstElementChild).not.toHaveClass("border-t");
    expect(libraries.previousElementSibling).toBeNull();
  });

  it.each([
    ["everyone", "shared", "The order the AI chose."],
    ["person", "per_person", "The order the AI chose."],
  ] as const)("says what best match means on a list for %s", async (agent_scope, build, words) => {
    open(SAVED({ agent_scope, build }));
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("switches web search off with a link when no search provider is set up", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, web_search_available: false });
    open(null);
    expect(await screen.findByRole("switch", { name: "Web search" })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Set one up in Settings" })).toHaveAttribute(
      "href",
      "/settings#connection-web",
    );
  });

  it("says so, and offers no try, with no AI provider", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, ai_ready: false });
    open(null);
    expect(await screen.findByRole("link", { name: "Add one in Settings" })).toBeInTheDocument();
    expect(await tryButton()).toBeDisabled();
  });

  it("can be retried when the status does not load", async () => {
    api.getAgentStatus.mockRejectedValueOnce(new ApiError(500, "Boom."));
    open(null);
    const section = await screen.findByRole("region", { name: "AI row" });
    await userEvent.click(await within(section).findByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("What should this row do?")).toBeInTheDocument();
  });

  it("is added as an agent row with no theme, keeping its own settings", async () => {
    open(null);
    const days = await screen.findByRole("spinbutton", { name: "New list every" });
    await userEvent.clear(days);
    await userEvent.type(days, "3");
    await userEvent.click(screen.getByRole("switch", { name: "Web search" }));
    await saveRow();
    await waitFor(() => expect(api.createCollection).toHaveBeenCalled());
    expect(api.createCollection.mock.calls[0]![0]).toMatchObject({
      theme_mode: "agent",
      theme_id: null,
      theme_days: 3,
      build: "shared",
      agent_scope: "everyone",
      agent_tools: ["trending", "web"],
    });
  });

  it("asks before a saved row changes who its list is for, and changes nothing on Cancel", async () => {
    open(SAVED());
    await userEvent.click(await screen.findByRole("button", { name: "A list for each person" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("list", { name: "What this changes" })).toHaveTextContent(
      "current list is dropped",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Same list for everyone" })).toHaveAttribute("aria-pressed", "true");

    await userEvent.click(screen.getByRole("button", { name: "A list for each person" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
    expect(screen.getByText(/makes one list per person: 2 people now/)).toBeInTheDocument();
    await saveRow();
    await waitFor(() => expect(api.updateCollection).toHaveBeenCalled());
    expect(api.updateCollection.mock.calls[0]![1]).toMatchObject({
      agent_scope: "person",
      build: "per_person",
      theme_mode: "agent",
    });
  });

  it("does not read a list made since the row was saved as an unsaved change", () => {
    expect(toInput(SAVED({ theme_id: 99 })).theme_id).toBeNull();
    expect(toInput(SAVED({ theme_mode: "fixed", theme_id: 99 })).theme_id).toBe(99);
  });
});

describe("RowEditor: trying an agent row", () => {
  it.each([
    ["everyone", "It uses your AI plan."],
    ["person", "It uses your AI provider, which may cost money."],
  ] as const)("with both an API key and an AI plan, a list for %s says which a try uses", async (scope, words) => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, ai_ready: true, plan_ready: true });
    open(SAVED({ agent_scope: scope }));

    const panel = await screen.findByRole("region", { name: "Try it" });
    expect(await within(panel).findByText(`Nothing is written to Plex. ${words}`)).toBeInTheDocument();
  });

  it("sends the form's own size and limits, then shows the list and what was looked up", async () => {
    api.getAgentRun.mockResolvedValueOnce(run({ status: "running", picks: [], steps: [], finished_at: null }));
    open(SAVED({ max_runtime: 110, size: 12 }));
    await userEvent.click(await tryButton());
    expect(await screen.findByText(/Looking things up/)).toBeInTheDocument();
    expect(screen.getByText("Trying it")).toHaveAttribute("role", "status");
    expect(await screen.findByText("Back in the ring", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({ size: 12, max_runtime: 110, user_id: null });
    expect(screen.getByText("The film it is about")).toBeInTheDocument();
    expect(screen.getByText("Your library: “boxing”")).toBeInTheDocument();
    expect(screen.getByText("Trending movies this week")).toBeInTheDocument();
    expect(screen.getByText("Web search: “rocky news”")).toBeInTheDocument();
    expect(screen.getByText("24 seconds, 78,000 tokens")).toBeInTheDocument();
    expect(screen.getByText("Tried it: 1 title")).toHaveAttribute("role", "status");
    expect(api.getAgentRun).toHaveBeenCalledTimes(2);
  });

  it("stops asking about a run once the page is left", async () => {
    api.getAgentRun.mockResolvedValue(run({ status: "running", finished_at: null }));
    open(SAVED());
    await userEvent.click(await tryButton());
    await waitFor(() => expect(api.getAgentRun).toHaveBeenCalledTimes(1));
    cleanup();
    await new Promise((resolve) => setTimeout(resolve, 2500));
    expect(api.getAgentRun).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["failed", "The AI found fewer than 6 usable titles."],
    ["capped", "It used all its tokens without finishing a list."],
  ] as const)("shows a %s run's own sentence", async (status, error) => {
    api.getAgentRun.mockResolvedValue(run({ status, error, picks: [] }));
    open(SAVED());
    await userEvent.click(await tryButton());
    expect(await screen.findByRole("alert")).toHaveTextContent(error);
    expect(screen.queryByRole("list", { name: "Titles" })).not.toBeInTheDocument();
  });

  it("shows why a second try at once is refused", async () => {
    api.tryAgentRow.mockRejectedValue(new ApiError(409, "Another try is still running. Wait for it to finish."));
    open(SAVED());
    await userEvent.click(await tryButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("Another try is still running.");
    expect(api.getAgentRun).not.toHaveBeenCalled();
  });
});

describe("RowEditor: changing an agent row's list", () => {
  it("adds and removes remembered changes at once", async () => {
    const added = { text: "No horror", added_at: "2026-12-21T00:00:00Z" };
    api.addAgentChange.mockResolvedValue({ changes: [added] });
    open(SAVED());
    expect(await screen.findByText("No changes asked for yet.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Ask for a change"), "No horror");
    await userEvent.click(screen.getByRole("button", { name: "Change it" }));
    await waitFor(() => expect(api.addAgentChange).toHaveBeenCalledWith(1, "No horror"));
    await waitFor(() => expect(screen.getByLabelText("Ask for a change")).toHaveValue(""));
  });

  it("lists the changes and removes one by when it was added", async () => {
    api.removeAgentChange.mockResolvedValue({ changes: [] });
    open(SAVED({ agent_changes: [{ text: "No horror", added_at: "2026-12-21T00:00:00Z" }] }));
    await userEvent.click(await screen.findByRole("button", { name: "Remove: No horror" }));
    await waitFor(() => expect(api.removeAgentChange).toHaveBeenCalledWith(1, "2026-12-21T00:00:00Z"));
  });

  it("makes a new list now, and says why the last one failed", async () => {
    api.getAgentRuns.mockResolvedValue({
      runs: [run({ id: 9, status: "failed", cause: "owner", error: "The AI provider isn't answering." })],
    });
    api.makeAgentList.mockResolvedValue({ run_ids: [10] });
    open(SAVED());
    expect(await screen.findByRole("list", { name: "Lists that failed" })).toHaveTextContent(
      "The AI provider isn't answering.",
    );
    await userEvent.click(screen.getByRole("button", { name: "Make a new list now" }));
    await waitFor(() => expect(api.makeAgentList).toHaveBeenCalledWith(1));
  });

  it("makes no list while the AI is paused, and says how to turn it back on", async () => {
    open(SAVED({ ai_paused: true }));
    expect(await screen.findByRole("button", { name: "Make a new list now" })).toBeDisabled();
    expect(
      screen.getByText("AI is paused for this row. Turn off Pause AI for this row to make a new list."),
    ).toBeInTheDocument();
  });

  it("shows the saved row's latest list and its look-ups", async () => {
    api.getAgentRuns.mockResolvedValue({ runs: [run({ cause: "owner" })] });
    open(SAVED());
    const latest = await screen.findByRole("region", { name: "The latest list" });
    expect(latest).toHaveTextContent("Rocky (1976)");
    expect(latest).toHaveTextContent("Your library: “boxing”");
  });

  it("waits for the row to be added first", async () => {
    open(null);
    expect(await screen.findByText("Add the row first, then ask for changes here.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make a new list now" })).not.toBeInTheDocument();
    expect(api.getAgentRuns).not.toHaveBeenCalled();
  });
});

describe("RowEditor: an AI agent row's examples", () => {
  const example = (start: string) => screen.findByRole("button", { name: new RegExp(`^${start}`) });
  const added = async () => {
    await saveRow();
    await waitFor(() => expect(api.createCollection).toHaveBeenCalled());
    return api.createCollection.mock.calls[0]![0];
  };

  it("keeps the examples closed until Examples is pressed when the box has words", async () => {
    open(SAVED());
    const hidden = await example("Start from what this person finished");
    expect(hidden).not.toBeVisible();

    await userEvent.click(screen.getByText("Examples"));

    expect(hidden).toBeVisible();
  });

  it("opens the examples on an empty box", async () => {
    open(SAVED({ agent_prompt: "" }));
    expect(await example("Start from what this person finished")).toBeVisible();
  });

  it("shows every example with a new list, in two groups, and none that keeps one", async () => {
    open(null);
    const simple = await screen.findByRole("list", { name: "Simple" });
    expect(within(simple).getAllByRole("button")).toHaveLength(2);
    expect(within(screen.getByRole("list", { name: "Detailed" })).getAllByRole("button")).toHaveLength(5);
    expect(screen.queryByRole("button", { name: /^Heist films/ })).not.toBeInTheDocument();
    expect(await example("What people are talking about right now")).toHaveTextContent(
      "Same list for everyone, new every day",
    );
    expect(await example("Films and shows people are talking about right now\\.")).toHaveTextContent(
      "Same list for everyone, new every week, and titles to ask for",
    );
  });

  it("fills the request and its settings without asking, over a request nobody typed", async () => {
    open(null);
    await userEvent.click(await example("Start from what this person finished"));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("What should this row do?")).toHaveValue(
      "Start from what this person finished lately. Skip the famous titles and find well-rated ones they have probably never noticed.",
    );
    expect(await added()).toMatchObject({
      agent_scope: "person",
      build: "per_person",
      agent_tools: ["similar"],
      theme_days: 7,
      agent_history: 200,
      agent_ask_missing: false,
    });
  });

  it("leaves out a tool this install does not have", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, popular_available: false });
    open(null);
    await userEvent.click(await example("Films and shows this person would enjoy tonight"));

    expect(await added()).toMatchObject({ agent_tools: ["similar"], theme_days: 1, agent_history: 100 });
  });

  it("asks before replacing a typed request", async () => {
    open(null);
    const box = await screen.findByLabelText("What should this row do?");
    await userEvent.clear(box);
    await userEvent.type(box, "Only films about trains");
    await userEvent.click(await example("Look up this week’s film news"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Keep editing" }));
    expect(box).toHaveValue("Only films about trains");

    await userEvent.click(await example("Look up this week’s film news"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Use this example" }));
    expect(box).toHaveValue(
      "Look up this week’s film news, pick one director or actor in it, and build the row from their work. Choose someone different each time.",
    );
  });

  it("says what changes when an example moves a saved row to a list each", async () => {
    open(SAVED({ agent_prompt: "What people are talking about right now that we already have" }));
    await userEvent.click(await example("Start from this person’s Watchlist"));

    expect(await screen.findByRole("dialog")).toHaveTextContent("The row’s current list is dropped.");
  });

  it.each([
    [true, 1],
    [false, 0],
  ])("offers titles to ask for only with requests on (%s)", async (requests_on, offered) => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, requests_on });
    open(null);
    await screen.findByRole("list", { name: "Simple" });

    expect(screen.queryAllByRole("button", { name: /Name the good ones we don’t have yet/ })).toHaveLength(offered);
  });

  it.each([
    [true, 1],
    [false, 0],
  ])("offers the film news example only with web search set up (%s)", async (web_search_available, offered) => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, web_search_available });
    open(null);
    await screen.findByRole("list", { name: "Simple" });

    expect(screen.queryAllByRole("button", { name: /^Look up this week’s film news/ })).toHaveLength(offered);
  });

  it("offers no list for each person with only an AI plan", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, ai_ready: false, plan_ready: true });
    open(null);
    await screen.findByRole("list", { name: "Simple" });

    expect(screen.queryByRole("button", { name: /A list for each person, new every/ })).not.toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Simple" })).getAllByRole("button")).toHaveLength(1);
    expect(within(screen.getByRole("list", { name: "Detailed" })).getAllByRole("button")).toHaveLength(3);
  });
});

describe("RowEditor: an AI agent row's rules", () => {
  it("follow the request, under their own name, with what is only a preference set apart", async () => {
    open(SAVED({ recency: 0.5 }));
    const rules = await screen.findByRole("region", { name: "Rules for every list" });

    expect(rules).toHaveTextContent("Shortlist refuses titles outside them.");
    expect(screen.queryByRole("region", { name: "What goes in" })).not.toBeInTheDocument();
    const links = within(screen.getByRole("navigation", { name: "Row settings sections" })).getAllByRole("link");
    expect(links.slice(0, 4).map((link) => link.textContent)).toEqual(["AI row", "Try it", "Rules", "Name & look"]);
    expect(within(rules).getByRole("heading", { name: "A preference" })).toBeInTheDocument();
    expect(within(rules).getByRole("heading", { name: "Order on Plex" })).toBeInTheDocument();
    expect(within(rules).getByText("Your request wins if it says otherwise.")).toBeInTheDocument();
    expect(within(rules).getByRole("button", { name: "The AI’s order" })).toBeInTheDocument();
    expect(within(rules).queryByText("Server defaults")).not.toBeInTheDocument();
  });

  it("folds what it can look at and AI use to a line saying what is on", async () => {
    open(SAVED({ agent_tools: ["similar", "trending"], agent_max_steps: 10, agent_max_tokens: 150_000 }));

    const sources = await screen.findByText("Your library, similar titles, trending charts");
    expect(sources.closest("details")).not.toHaveAttribute("open");
    const use = screen.getByText(`Stops after 10 replies or ${(150_000).toLocaleString()} tokens a list`);
    expect(use.closest("details")).not.toHaveAttribute("open");
  });

  it("opens what it can look at when something switched on can't work", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, web_search_available: false });
    open(SAVED({ agent_tools: ["web"] }));

    expect((await screen.findByText("Your library, web search")).closest("details")).toHaveAttribute("open");
  });

  it("opens AI use when the last list hit a limit", async () => {
    api.getAgentRuns.mockResolvedValue({ runs: [run({ status: "capped", picks: [], error: "Out of replies." })] });
    open(SAVED());

    const use = await screen.findByText(/^Stops after/);
    await waitFor(() => expect(use.closest("details")).toHaveAttribute("open"));
  });
});

describe("RowEditor: what an AI agent row can look at", () => {
  it("offers their watching and Watchlist on a list for each person only", async () => {
    open(SAVED());
    await screen.findByLabelText("What should this row do?");
    expect(screen.queryByRole("switch", { name: "Their Watchlist" })).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Newest" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "A list for each person" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));

    expect(screen.getByRole("switch", { name: "Their Watchlist" })).not.toBeChecked();
    expect(within(screen.getByRole("group", { name: "Newest" })).getAllByRole("button")).toHaveLength(4);
    expect(screen.getByText(/their ratings go to your AI provider without their name/)).toBeInTheDocument();
  });

  it("drops the Watchlist when the list becomes one for everyone", async () => {
    open(SAVED({ agent_scope: "person", build: "per_person", agent_tools: ["watchlist", "similar"] }));
    await userEvent.click(await screen.findByRole("button", { name: "Same list for everyone" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Change it" }));
    await saveRow();
    await waitFor(() => expect(api.updateCollection).toHaveBeenCalled());

    expect(api.updateCollection.mock.calls[0]![1]).toMatchObject({ agent_tools: ["similar"] });
  });

  it("switches off what needs more people or Find missing titles", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, popular_available: false, requests_on: false });
    open(SAVED());

    expect(await screen.findByRole("switch", { name: "What people here watch" })).toBeDisabled();
    expect(screen.getByRole("switch", { name: "Also ask for titles you don’t have" })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Turn on Find missing titles" })).toHaveAttribute(
      "href",
      "/settings#requests",
    );
  });

  it("asks how many searches only with web search on", async () => {
    open(SAVED());
    await screen.findByLabelText("What should this row do?");
    expect(screen.queryByLabelText("Searches a list, at most")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("switch", { name: "Web search" }));

    expect(screen.getByLabelText("Searches a list, at most")).toHaveValue(6);
  });

  it("counts replies, and what a month of lists costs from the last one", async () => {
    api.getAgentRuns.mockResolvedValue({ runs: [run({ cause: "owner", tokens: 31_000 })] });
    open(SAVED({ theme_days: 1 }));

    expect(await screen.findByText(/The last list used 31,000 tokens/)).toHaveTextContent(
      `That is about ${(930_000).toLocaleString()} a month.`,
    );
    expect(screen.getByLabelText("Stop after")).toHaveAccessibleDescription(
      "replies One reply can hold several look-ups.",
    );
  });

  it("fetches what the AI is told only once opened", async () => {
    api.getAgentInstructions.mockResolvedValue({ text: "You build one row." });
    open(SAVED({ size: 12 }));
    const summary = await screen.findByText("What the AI is told");
    expect(api.getAgentInstructions).not.toHaveBeenCalled();

    await userEvent.click(summary);

    expect(await screen.findByText("You build one row.")).toBeInTheDocument();
    expect(api.getAgentInstructions).toHaveBeenCalledWith({ scope: "everyone", size: 12, askMissing: false });
  });

  it("sends a try the row's own limits, and lists the titles to ask for", async () => {
    api.getAgentRun.mockResolvedValue(
      run({
        missing: [{ tmdb_id: 9, media: "movie", title: "Southpaw", year: 2015, reason: "Another boxing film" }],
        steps: [
          { tool: "popular_here", asked: "", found: 4 },
          { tool: "similar_titles", asked: "Rocky", found: 3 },
          { tool: "their_watchlist", asked: "", found: 2 },
        ],
      }),
    );
    open(SAVED({ agent_max_searches: 3, agent_history: 100, agent_ask_missing: true, watched_pct: 0 }));
    await userEvent.click(await tryButton());

    expect(await screen.findByRole("list", { name: "Titles to ask for" })).toHaveTextContent("Southpaw (2015)");
    expect(api.tryAgentRow.mock.calls[0]![0]).toMatchObject({
      max_searches: 3,
      history: 100,
      ask_missing: true,
      watched_pct: 0,
    });
    const tried = within(screen.getByRole("region", { name: "Try it" }));
    expect(tried.getByText("What people here watch")).toBeInTheDocument();
    expect(tried.getByText("Titles like “Rocky”")).toBeInTheDocument();
    expect(tried.getByText("Their Watchlist")).toBeInTheDocument();
  });
});

describe("an agent row's words", () => {
  const PERSON = () => SAVED({ agent_scope: "person", build: "per_person", theme_id: null });
  const NEVER_BUILT = { first_delivered_at: null, last_delivered_at: null };

  it("is titled for what it is when each person has their own list", async () => {
    open(PERSON());
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("AI row, a list each");
  });

  it.each(["everyone", "person"] as const)("has no refresh cycle to set on a row for %s", async (scope) => {
    open(scope === "person" ? PERSON() : SAVED());
    expect(await screen.findByText(/Its titles change when the AI makes a new list/)).toBeInTheDocument();
    expect(screen.queryByText("Titles refresh every…")).not.toBeInTheDocument();
    expect(screen.queryByText(/on a cycle of/)).not.toBeInTheDocument();
  });

  it.each([
    ["person", "Each refresh makes a new AI list for that person and uses tokens."],
    ["everyone", "Each refresh makes a new AI list and uses tokens."],
  ] as const)("says what a refresh after a watch costs on a row for %s", async (scope, words) => {
    const triggers = [
      { event: "finished_film", genres: [], genre_rule: "only", libraries: [], any_library: false, in_row: false },
    ] as Collection["triggers"];
    open(scope === "person" ? { ...PERSON(), triggers } : SAVED({ triggers }));
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("says why What people here watch can't be switched on", async () => {
    api.getAgentStatus.mockResolvedValue({ ...STATUS, popular_available: false });
    open(SAVED({ agent_tools: [] }));
    expect(await screen.findByText("No two people here have watched the same title yet.")).toBeInTheDocument();
  });

  it.each([
    ["everyone", "What two or more people here have watched, and how many of them. Nobody is named."],
    ["person", "What two or more people here watched in the last 30 days. Nobody is named."],
  ])("says what a list for %s hears about what people here watch", async (scope, words) => {
    open(scope === "person" ? PERSON() : SAVED());
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("offers no try while AI is paused for the row", async () => {
    open({ ...SAVED(), ai_paused: true });
    expect(
      await screen.findByText("AI is paused for this row. Turn off Pause AI for this row to try it."),
    ).toBeInTheDocument();
    expect(await tryButton()).toBeDisabled();
  });

  it("says what pausing does", async () => {
    open(SAVED());
    expect(await screen.findByText("Stops AI spending on this row. It keeps its current list.")).toBeInTheDocument();
  });

  it("gives the next step for a row with no list", async () => {
    api.getCollectionEffectiveness.mockResolvedValue(NEVER_BUILT);
    open(PERSON());
    expect(await screen.findByText("No list yet. Run now makes the first one.")).toBeInTheDocument();
  });
});
