import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AgentStatus, Collection } from "@/lib/types";
import { RowsSuggestedPage } from "@/pages/rows-suggested";
import { foundIdeas, rowIdea } from "@/test/support/idea-fixtures";
import { testClient } from "@/test/support/render-app";
import { DEFAULT_ROW, wizardFacts, wizardUser } from "@/test/support/wizard-fixtures";

const api = vi.hoisted(() => ({
  getAgentStatus: vi.fn(),
  getRowIdeas: vi.fn(),
  findRowIdeas: vi.fn(),
  listCollections: vi.fn(),
  getWizardFacts: vi.fn(),
  getSettings: vi.fn(),
  getUsers: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

const PLAN = {
  ai_ready: true,
  web_search_available: false,
  trending_available: true,
  library_indexed: true,
  popular_available: true,
  requests_on: false,
} as AgentStatus;
const NOTHING_YET = foundIdeas({ run: null, ideas: [], found_at: null });
const RUNNING = foundIdeas({
  run: { ...foundIdeas().run!, status: "running", finished_at: null },
  ideas: [],
  found_at: null,
});

beforeEach(() => {
  vi.resetAllMocks();
  api.getAgentStatus.mockResolvedValue(PLAN);
  api.getRowIdeas.mockResolvedValue(NOTHING_YET);
  api.listCollections.mockResolvedValue([DEFAULT_ROW]);
  api.getWizardFacts.mockResolvedValue(wizardFacts());
  api.getSettings.mockResolvedValue({});
  api.getUsers.mockResolvedValue([wizardUser(4, "Alex", 1)]);
});

function NewRow() {
  const { search, state } = useLocation();
  return <p>{`${search} ${JSON.stringify(state)}`}</p>;
}

function open() {
  const router = createMemoryRouter(
    [
      { path: "/rows/suggested", element: <RowsSuggestedPage /> },
      { path: "/rows/new/full", element: <NewRow /> },
    ],
    { initialEntries: ["/rows/suggested"] },
  );
  render(
    <QueryClientProvider client={testClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const ideas = () => screen.findByRole("region", { name: "Ideas from your AI" });

describe("Choose your rows, with an AI connected", () => {
  it("offers ideas first and the two questions after them", async () => {
    open();
    const find = within(await ideas()).getByRole("button", { name: "Find ideas" });
    await waitFor(() => expect(find).toBeEnabled());
    expect(screen.getByRole("heading", { name: "Or answer two questions" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Connect an AI" })).not.toBeInTheDocument();
  });

  it("says that it uses the AI plan", async () => {
    api.getSettings.mockResolvedValue({ "curator.provider": "plan" });
    open();
    expect(await ideas()).toHaveTextContent("It uses your AI plan.");
    expect(await ideas()).not.toHaveTextContent("tokens");
  });

  it("warns that an API key pays by the token", async () => {
    api.getSettings.mockResolvedValue({ "curator.provider": "anthropic" });
    open();
    expect(await ideas()).toHaveTextContent("which may cost money. One search uses about 100,000 tokens.");
  });

  it("looks for ideas when asked and shows them once found", async () => {
    api.findRowIdeas.mockImplementation(async () => {
      api.getRowIdeas.mockResolvedValue(foundIdeas());
      return { run_id: 5 };
    });
    open();
    await userEvent.click(within(await ideas()).getByRole("button", { name: "Find ideas" }));

    const idea = await screen.findByRole("listitem", { name: "Crooks and Capers" });
    expect(api.findRowIdeas).toHaveBeenCalledTimes(1);
    expect(idea).toHaveTextContent("Same for everyone · Films");
    expect(idea).toHaveTextContent("Crime films are watched here far more than their share of the shelves.");
    expect(idea).toHaveTextContent("Heat (1995)");
    expect(idea).toHaveTextContent("21% of the films watched, by 6 people.");
    expect(screen.getByRole("button", { name: "Find new ideas" })).toBeInTheDocument();
    expect(screen.getByText(/It took 35 seconds, 71,457 tokens\./)).toBeInTheDocument();
  });

  it("goes on showing a search that was already running, and can't start a second one", async () => {
    api.getRowIdeas.mockResolvedValue(RUNNING);
    open();
    expect(await screen.findByText("Looking for ideas. This takes a minute or two.")).toBeInTheDocument();
    expect(within(await ideas()).getByRole("button", { name: /Find ideas/ })).toBeDisabled();
  });

  it("keeps asking about a running search until it has ended", async () => {
    api.getRowIdeas.mockResolvedValueOnce(RUNNING).mockResolvedValue(foundIdeas());
    open();
    expect(await screen.findByText("Looking for ideas. This takes a minute or two.")).toBeInTheDocument();
    expect(await screen.findByRole("listitem", { name: "Crooks and Capers" }, { timeout: 8000 })).toBeInTheDocument();
  });

  it("leaves tokens out for a plan that doesn't report them", async () => {
    api.getRowIdeas.mockResolvedValue(foundIdeas({ run: { ...foundIdeas().run!, tokens: 0 } }));
    open();
    expect(await screen.findByText(/It took 35 seconds\./)).toBeInTheDocument();
  });

  it("says why a search failed and keeps the ideas found before it", async () => {
    api.getRowIdeas.mockResolvedValue(
      foundIdeas({ run: { ...foundIdeas().run!, status: "failed", error: "Your Claude plan has reached its limit." } }),
    );
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("Your Claude plan has reached its limit.");
    expect(screen.getByRole("listitem", { name: "Crooks and Capers" })).toBeInTheDocument();
    // The cost line is about the search that found these, and that wasn't the newest one.
    expect(screen.queryByText(/It took/)).not.toBeInTheDocument();
  });

  it("shows the server's answer when a search can't start", async () => {
    api.findRowIdeas.mockRejectedValue(new ApiError(409, "Shortlist is already looking for ideas."));
    open();
    await userEvent.click(within(await ideas()).getByRole("button", { name: "Find ideas" }));
    expect(await screen.findByText(/Shortlist is already looking for ideas\./)).toBeInTheDocument();
  });

  it("can't look before the libraries have been read, and says where to do that", async () => {
    api.getAgentStatus.mockResolvedValue({ ...PLAN, library_indexed: false });
    open();
    expect(within(await ideas()).getByRole("button", { name: "Find ideas" })).toBeDisabled();
    expect(within(await ideas()).getByRole("link", { name: "Library page" })).toHaveAttribute("href", "/library");
  });

  it("opens the new row form filled in from the idea", async () => {
    api.getRowIdeas.mockResolvedValue(foundIdeas());
    open();
    await userEvent.click(await screen.findByRole("link", { name: "Set up this row" }));
    const form = await screen.findByText(/template=ai-agent/);
    expect(form).toHaveTextContent('"agent_prompt":"Heist films with a sense of humour."');
    expect(form).toHaveTextContent('"name":"Crooks and Capers"');
  });

  it("links to the row instead once an idea has been made into one", async () => {
    api.getRowIdeas.mockResolvedValue(foundIdeas({ ideas: [rowIdea(), rowIdea({ name: "One Season and Done" })] }));
    api.listCollections.mockResolvedValue([DEFAULT_ROW, { ...DEFAULT_ROW, id: 9, name: "Crooks and Capers" } as Collection]);
    open();
    expect(await screen.findByRole("link", { name: "You have this row" })).toHaveAttribute("href", "/rows/9");
    expect(screen.getAllByRole("link", { name: "Set up this row" })).toHaveLength(1);
  });
});

describe("Choose your rows, without an AI", () => {
  it("asks the two questions and says what connecting one adds", async () => {
    api.getAgentStatus.mockResolvedValue({ ...PLAN, ai_ready: false });
    open();
    expect(await screen.findByRole("link", { name: "Connect an AI" })).toHaveAttribute(
      "href",
      "/settings/connections#connections-ai",
    );
    expect(screen.queryByRole("region", { name: "Ideas from your AI" })).not.toBeInTheDocument();
    expect(api.getRowIdeas).not.toHaveBeenCalled();
  });

  it("only asks the questions when it can't tell whether there is an AI", async () => {
    api.getAgentStatus.mockRejectedValue(new Error("offline"));
    open();
    await waitFor(() => expect(api.getAgentStatus).toHaveBeenCalled());
    expect(await screen.findByText(/Answer two questions and see real titles/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Connect an AI" })).not.toBeInTheDocument();
  });
});
