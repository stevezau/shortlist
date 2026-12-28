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
  requirements: { capabilities: ["rows.update"] },
  effects: [{ kind: "assistant.converge" }],
  lines: {
    change: ["Name: from Weekend to Weekend picks."],
    access: ["Lets the assistant: change rows"],
    after: ["Renames Weekend picks on Plex."],
  },
  first_delivery: false,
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

  it("shows the server's lines for what changes, what it touches and what happens next", async () => {
    renderPage();

    expect(await screen.findByText("Rename the weekend row")).toBeInTheDocument();
    for (const line of [...PENDING.lines.change, ...PENDING.lines.access, ...PENDING.lines.after]) {
      expect(screen.getByText(line)).toBeInTheDocument();
    }
    expect(screen.getByText("Needs approval")).toBeInTheDocument();
    expect(getChange).toHaveBeenCalledWith("chg1");
  });

  it("renders only those lines, never the stored plan's field names", async () => {
    renderPage();

    await screen.findByText("Rename the weekend row");
    expect(screen.queryByText(/assistant\.converge|rows\.update|new_name|content hash/i)).not.toBeInTheDocument();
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

  it("shows the server's reason for refusing, and records nothing", async () => {
    approveChange.mockRejectedValue(new ApiError(409, "This plan has already been applied."));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Approve this change" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This plan has already been applied.");
    expect(screen.queryByText(/Approval recorded/)).toBeNull();
  });
});
