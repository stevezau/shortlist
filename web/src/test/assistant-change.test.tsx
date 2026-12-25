import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { AssistantChangePage } from "@/pages/assistant-change";

const { getAssistantChange, approveAssistantChange } = vi.hoisted(() => ({
  getAssistantChange: vi.fn(),
  approveAssistantChange: vi.fn(() => Promise.resolve({})),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSession: () => Promise.resolve({ authenticated: true }),
      getAssistantChange,
      approveAssistantChange,
    },
  };
});

describe("AssistantChangePage", () => {
  it("shows what an owner is approving in everyday words, with every stored field", async () => {
    getAssistantChange.mockResolvedValue({
      id: "c1",
      kind: "settings.update",
      summary: { description: "Change the row size", row_size: { before: 10, after: 15 } },
      requirements: { permissions: ["settings.write"] },
      effects: [],
      approved: false,
      expires_at: "2099-01-01T00:00:00Z",
      content_hash: "abc123",
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/assistant/changes/c1"]}>
          <Routes>
            <Route path="/assistant/changes/:changeId" element={<AssistantChangePage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("Change the row size")).toBeInTheDocument();
    expect(screen.getByText("settings update")).toBeInTheDocument();
    expect(screen.getByText("before: 10, after: 15")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Permissions it needs" })).toBeInTheDocument();
    expect(screen.queryByText(/content hash|grant revision|mint credentials/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Approve this change" }));
    expect(approveAssistantChange).toHaveBeenCalledWith("c1");
  });
});
