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
      getCollectionEffectiveness: () => Promise.reject(new Error("no history")),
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

const STATUS = { ai_ready: true, web_search_available: true, trending_available: true, library_indexed: true };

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
    expect(screen.getByRole("button", { name: "Every week" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("switch", { name: "Trending charts" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "Web search" })).not.toBeChecked();
    expect(screen.getByText("Uses your Exa search from Settings.")).toBeInTheDocument();
    expect(screen.queryByText(/Row type:/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Lowest rating (out of 10)")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Longest it can run (minutes)")).toBeInTheDocument();
  });

  it("draws no divider above the libraries, which open What goes in", async () => {
    open(SAVED());
    await screen.findByLabelText("What should this row do?");
    const libraries = document.querySelector('[data-setting="libraries"]')!;
    expect(libraries).not.toHaveClass("border-t");
    expect(libraries.firstElementChild).not.toHaveClass("border-t");
    expect(libraries.previousElementSibling).toBeNull();
  });

  it.each([
    ["everyone", "shared", "The order the agent chose."],
    ["person", "per_person", "Strongest suggestions first, by how well each title matches what they watch."],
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
      "/settings#connections",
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
    const section = await screen.findByRole("region", { name: "AI agent" });
    await userEvent.click(await within(section).findByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("What should this row do?")).toBeInTheDocument();
  });

  it("is added as an agent row with no theme, keeping its own settings", async () => {
    open(null);
    await userEvent.click(await screen.findByRole("button", { name: "Every 3 days" }));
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
