import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { AssistantChangeReview } from "@/lib/types";
import { AssistantChangePage } from "@/pages/assistant-change";

const { getChange, approveChange } = vi.hoisted(() => ({ getChange: vi.fn(), approveChange: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getSession: () => Promise.resolve({ authenticated: true, login_required: true }),
      getAssistantChange: (id: string) => getChange(id),
      approveAssistantChange: (id: string) => approveChange(id),
    },
  };
});

const PENDING: AssistantChangeReview = {
  change_id: "chg1",
  grant_id: "grant1",
  client_id: "client1",
  kind: "row.update",
  summary: { description: "Rename the weekend row", new_name: "Weekend picks" },
  requirements: { row_access: "write" },
  effects: [{ plex_collections: "renamed in 2 libraries" }],
  content_hash: "abc123",
  expires_at: "2099-01-01T00:00:00Z",
  approved: false,
  operation_id: null,
};

function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/assistant/changes/chg1"]}>
        <Routes>
          <Route path="assistant/changes/:changeId" element={<AssistantChangePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const approveButton = () => screen.queryByRole("button", { name: "Approve this change" });

describe("AssistantChangePage", () => {
  beforeEach(() => {
    getChange.mockReset();
    getChange.mockResolvedValue(PENDING);
    approveChange.mockReset();
  });

  it("shows what the plan needs, what it will leave behind and what it touches", async () => {
    renderPage();

    expect(await screen.findByText("Rename the weekend row")).toBeInTheDocument();
    expect(screen.getByText("row access")).toBeInTheDocument();
    expect(screen.getByText("Weekend picks")).toBeInTheDocument();
    expect(screen.getByText("renamed in 2 libraries")).toBeInTheDocument();
    expect(screen.getByText("Needs approval")).toBeInTheDocument();
    expect(getChange).toHaveBeenCalledWith("chg1");
  });

  it("approves this plan, then shows it as approved with nothing left to press", async () => {
    getChange.mockResolvedValueOnce(PENDING).mockResolvedValue({ ...PENDING, approved: true });
    approveChange.mockResolvedValue({});
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Approve this change" }));

    expect(approveChange).toHaveBeenCalledWith("chg1");
    expect(await screen.findByText("Approved")).toBeInTheDocument();
    expect(screen.getByText(/Approval recorded/)).toBeInTheDocument();
    expect(approveButton()).toBeNull();
  });

  it.each([
    ["Approved", { approved: true }],
    ["Expired", { expires_at: "2020-01-01T00:00:00Z" }],
  ])("offers no approval for a plan that is %s", async (badge, change) => {
    getChange.mockResolvedValue({ ...PENDING, ...change });
    renderPage();

    expect(await screen.findByText(badge)).toBeInTheDocument();
    expect(approveButton()).toBeNull();
  });

  it("shows what an owner is approving in everyday words, with every stored field", async () => {
    getChange.mockResolvedValue({
      ...PENDING,
      kind: "settings.update",
      summary: { description: "Change the row size", row_size: { before: 10, after: 15 } },
      requirements: { permissions: ["settings.write"] },
    });
    renderPage();

    expect(await screen.findByText("Change the row size")).toBeInTheDocument();
    expect(screen.getByText("settings update")).toBeInTheDocument();
    expect(screen.getByText("before: 10, after: 15")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Permissions it needs" })).toBeInTheDocument();
    expect(screen.queryByText(/content hash|grant revision|mint credentials/i)).not.toBeInTheDocument();
  });

  it("shows the server's reason for refusing, and records nothing", async () => {
    approveChange.mockRejectedValue(new ApiError(409, "This plan has already been applied."));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Approve this change" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This plan has already been applied.");
    expect(screen.queryByText(/Approval recorded/)).toBeNull();
  });
});
