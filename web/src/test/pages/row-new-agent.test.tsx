import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
  return <p>full editor {location.search}</p>;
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

  it("with a ChatGPT plan only, offers both and says a list each needs an API key", async () => {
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
  ])("with a ChatGPT plan allowed on a schedule: %s, warns that no new list will be made: %d", async (allowed, count) => {
    getAgentStatus.mockResolvedValue({ ...status(false), plan_ready: true, plan_scheduled: allowed });
    renderPage();
    await userEvent.click(tiles().getByRole("button", { name: /^AI row/ }));
    await userEvent.click(await screen.findByRole("radio", { name: /^New list every/ }));

    expect(screen.queryAllByRole("link", { name: "Allow it in Settings" })).toHaveLength(count);
  });
});
