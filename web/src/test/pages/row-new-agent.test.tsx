import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RowNewPage } from "@/pages/row-new";

const { getAgentStatus } = vi.hoisted(() => ({ getAgentStatus: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getAgentStatus: () => getAgentStatus(),
      getUsers: () => Promise.resolve([]),
      getSettings: () => Promise.resolve({}),
      listCollections: () => Promise.resolve([]),
    },
  };
});

function FullEditor() {
  const location = useLocation();
  return (
    <>
      <p>full editor {location.search}</p>
      <output data-testid="arrived">{JSON.stringify(location.state)}</output>
    </>
  );
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      { path: "/rows/new", element: <RowNewPage /> },
      { path: "/rows/new/full", element: <FullEditor /> },
    ],
    { initialEntries: ["/rows/new"] },
  );
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const tiles = () => within(screen.getByRole("group", { name: "Kinds of row" }));
const status = (ai_ready: boolean) => ({
  ai_ready,
  web_search_available: false,
  trending_available: true,
  library_indexed: true,
});

describe("RowNewPage: the AI row tile", () => {
  beforeEach(() => getAgentStatus.mockReset());

  it("is first, and a new list on a schedule continues with the agent template", async () => {
    getAgentStatus.mockResolvedValue(status(true));
    renderPage();
    const first = tiles().getAllByRole("button")[0]!;
    expect(first).toHaveAccessibleName(/^AI row/);
    await userEvent.click(first);
    expect(screen.getByRole("radio", { name: "Keep the same list" })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: "New list every 7 days" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("full editor ?template=ai-agent")).toBeInTheDocument();
  });

  it("with no AI provider offers only a list you keep", async () => {
    getAgentStatus.mockResolvedValue(status(false));
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));

    expect(await screen.findByText(/You choose the genres and titles yourself/)).toBeInTheDocument();
    expect(tiles().getByRole("button", { name: /^AI row/ })).toHaveTextContent("or connect an AI to do it for you");
    expect(tiles().getByRole("button", { name: /^AI row/ })).not.toHaveTextContent("the AI fills it");
    expect(screen.getByRole("radio", { name: /^New list every/ })).toBeDisabled();
    expect(screen.getByRole("radio", { name: "Keep the same list" })).toBeChecked();
    expect(screen.queryByRole("textbox", { name: "What should this row be?" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add one in Settings" })).toHaveAttribute("href", "/settings#connections");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("full editor ?template=describe-a-row")).toBeInTheDocument();
  });

  it("with an AI plan only, offers both and says a list each needs an API key", async () => {
    getAgentStatus.mockResolvedValue({ ...status(false), plan_ready: true });
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));

    expect(await screen.findByText(/A list for each person needs an API key/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /^New list every/ })).toBeEnabled();
    expect(screen.getByRole("textbox", { name: "What should this row be?" })).toBeInTheDocument();
  });

  it.each([
    [false, 1],
    [true, 0],
  ])("with an AI plan allowed on a schedule: %s, warns that no new list will be made: %d", async (allowed, count) => {
    getAgentStatus.mockResolvedValue({ ...status(false), plan_ready: true, plan_scheduled: allowed });
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));
    await userEvent.click(await screen.findByRole("radio", { name: /^New list every/ }));

    expect(screen.queryAllByRole("link", { name: "Allow it in Settings" })).toHaveLength(count);
  });
});

describe("RowNewPage: picking a kind goes to what is next", () => {
  const scrolled: Element[] = [];

  beforeEach(() => {
    getAgentStatus.mockReset();
    getAgentStatus.mockResolvedValue(status(true));
    scrolled.length = 0;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this);
    };
  });

  afterEach(() => {
    delete (Element.prototype as Partial<Element>).scrollIntoView;
  });

  it("scrolls nothing on load", async () => {
    renderPage();
    await screen.findByRole("group", { name: "Kinds of row" });
    expect(scrolled).toHaveLength(0);
  });

  it("goes to the AI row's question with the cursor in the box, also on a second press", async () => {
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));
    const box = screen.getByRole("textbox", { name: "What should this row be?" });
    expect(box).toHaveFocus();
    expect(scrolled[0]).toContainElement(box);

    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));
    expect(box).toHaveFocus();
    expect(scrolled).toHaveLength(2);
  });

  it("goes to When does the list change? with no AI provider, which has no question", async () => {
    getAgentStatus.mockResolvedValue(status(false));
    renderPage();
    expect(await screen.findByText(/or connect an AI to do it for you/)).toBeInTheDocument();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));

    expect(scrolled).toHaveLength(1);
    expect(scrolled[0]).toHaveAccessibleName(/When does the list change\?/);
  });

  it.each([
    [/^Titles to ask for/, /8-second clip/],
    [/^Seasonal/, /Starts with films for Valentine’s Day/],
  ])("goes to the note under the tiles, without moving focus: %s", async (tile, note) => {
    renderPage();
    const button = tiles().getByRole("button", { name: tile });
    await userEvent.click(button);
    expect(scrolled).toHaveLength(1);
    expect(scrolled[0]).toHaveTextContent(note);
    expect(button).toHaveFocus();
  });
});

describe("RowNewPage: the AI row examples", () => {
  beforeEach(() => {
    getAgentStatus.mockReset();
    getAgentStatus.mockResolvedValue({ ...status(true), requests_on: true, web_search_available: true });
  });

  const openAi = async () => {
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));
    await screen.findByRole("list", { name: "Simple" });
  };
  const example = (start: string) => screen.getByRole("button", { name: new RegExp(`^${start}`) });
  const shown = (group: string) => within(screen.getByRole("list", { name: group })).getAllByRole("button");
  const arrived = async () => {
    await userEvent.click(screen.getByRole("button", { name: /^(Continue|Write the list)$/ }));
    return JSON.parse((await screen.findByTestId("arrived")).textContent!) as Record<string, unknown>;
  };

  it("shows three of each group until More examples is pressed", async () => {
    await openAi();
    expect(shown("Simple")).toHaveLength(3);
    expect(shown("Detailed")).toHaveLength(3);

    await userEvent.click(screen.getByRole("button", { name: "More examples" }));

    expect(shown("Simple")).toHaveLength(4);
    expect(shown("Detailed")).toHaveLength(5);
    expect(screen.queryByRole("button", { name: "More examples" })).not.toBeInTheDocument();
  });

  it("fills the box, keeps one list and sends the words as the brief", async () => {
    await openAi();
    expect(example("Heist films")).toHaveTextContent("One list, kept");
    await userEvent.click(example("Heist films"));

    expect(screen.getByRole("textbox", { name: "What should this row be?" })).toHaveValue("Heist films");
    expect(screen.getByRole("radio", { name: "Keep the same list" })).toBeChecked();
    const state = await arrived();
    expect(state).toMatchObject({ brief: "Heist films", write: true });
    expect(state).not.toHaveProperty("agent_tools");
  });

  it("carries everything a new-list example sets into the full editor", async () => {
    await openAi();
    await userEvent.click(screen.getByRole("button", { name: "More examples" }));
    await userEvent.click(example("Start from what this person finished"));

    expect(screen.getByRole("radio", { name: "New list every 7 days" })).toBeChecked();
    expect(await arrived()).toMatchObject({
      agent_prompt: expect.stringContaining("Start from what this person finished"),
      agent_scope: "person",
      build: "per_person",
      agent_tools: ["similar"],
      agent_history: 200,
      agent_ask_missing: false,
      theme_days: 7,
    });
  });

  it("drops the example's settings when the box is emptied", async () => {
    await openAi();
    await userEvent.click(screen.getByRole("button", { name: "More examples" }));
    await userEvent.click(example("Films and shows people are talking about"));
    const line = "Same list for everyone, new every week, and titles to ask for";
    expect(screen.getByText(line, { selector: "p" })).toBeInTheDocument();
    const box = screen.getByRole("textbox", { name: "What should this row be?" });
    await userEvent.type(box, " Films only.");
    expect(screen.getByText(line, { selector: "p" })).toBeInTheDocument();

    await userEvent.clear(box);
    await userEvent.type(box, "Films about trains");
    expect(screen.queryByText(line, { selector: "p" })).not.toBeInTheDocument();

    const state = await arrived();
    expect(state).toMatchObject({ agent_prompt: "Films about trains" });
    for (const field of ["agent_scope", "build", "agent_tools", "agent_history", "agent_ask_missing"]) {
      expect(state).not.toHaveProperty(field);
    }
  });

  it("moves focus to the first newly shown example", async () => {
    await openAi();
    await userEvent.click(screen.getByRole("button", { name: "More examples" }));

    expect(example("Films and shows this person would enjoy tonight")).toHaveFocus();
  });

  it("asks before replacing typed words", async () => {
    await openAi();
    const box = screen.getByRole("textbox", { name: "What should this row be?" });
    await userEvent.type(box, "Films about trains");
    await userEvent.click(example("Heist films"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Keep editing" }));
    expect(box).toHaveValue("Films about trains");

    await userEvent.click(example("Heist films"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Use this example" }));
    expect(box).toHaveValue("Heist films");
  });
});
