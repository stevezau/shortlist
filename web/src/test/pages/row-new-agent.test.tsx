import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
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

describe("RowNewPage: the AI agent tile", () => {
  beforeEach(() => getAgentStatus.mockReset());

  it("is first, and Continue opens the full editor with the agent template", async () => {
    getAgentStatus.mockResolvedValue(status(true));
    renderPage();
    const first = tiles().getAllByRole("button")[0]!;
    expect(first).toHaveAccessibleName(/^AI agent/);
    await userEvent.click(first);
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("full editor ?template=ai-agent")).toBeInTheDocument();
  });

  it("with no AI provider says so and links to Settings instead of being picked", async () => {
    getAgentStatus.mockResolvedValue(status(false));
    renderPage();
    const tile = await tiles().findByRole("link", { name: /AI agent.*Needs an AI provider/ });
    expect(tile).toHaveAttribute("href", "/settings#connections");
    await waitFor(() => expect(tiles().queryByRole("button", { name: /^AI agent/ })).not.toBeInTheDocument());
  });
});
