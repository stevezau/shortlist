import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AssistantAccessCard } from "@/components/settings/assistant-access-card";
import type * as ApiModule from "@/lib/api";
import type { AssistantStatus } from "@/lib/types";

const { getAssistantStatus, saveAssistantAddress } = vi.hoisted(() => ({
  getAssistantStatus: vi.fn<() => Promise<AssistantStatus>>(),
  saveAssistantAddress: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { ...actual.api, getAssistantStatus, saveAssistantAddress },
  };
});

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AssistantAccessCard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function status(enabled: boolean): AssistantStatus {
  return {
    enabled,
    address: enabled ? "https://media.example/shortlist" : null,
    resource: enabled ? "https://media.example/shortlist/mcp" : null,
    sign_in: enabled,
    set_by_container: false,
    configuration_error: null,
  };
}

describe("AssistantAccessCard", () => {
  beforeEach(() => { getAssistantStatus.mockReset(); });

  it("says where it is on, and links to connecting an app", async () => {
    getAssistantStatus.mockResolvedValue(status(true));
    renderCard();

    expect(await screen.findByText("On at https://media.example/shortlist")).toBeVisible();
    expect(screen.getByRole("link", { name: "Connect an app" })).toHaveAttribute("href", "/assistant-access");
    expect(screen.queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
  });

  it("turns on from here, without a restart", async () => {
    getAssistantStatus.mockResolvedValue(status(false));
    saveAssistantAddress.mockResolvedValue(status(true));
    renderCard();

    expect(await screen.findByText("Off")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Connect an app" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("link", { name: "Connect an app" })).toBeVisible();
  });

  it("does not invent a status while loading", () => {
    getAssistantStatus.mockReturnValue(new Promise(() => {}));
    renderCard();
    expect(screen.queryByText("Off")).not.toBeInTheDocument();
    expect(screen.queryByText(/^On at/)).not.toBeInTheDocument();
  });

  it("lets the owner retry a status error", async () => {
    getAssistantStatus.mockRejectedValueOnce(new Error("Unavailable"));
    renderCard();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.queryByText("Off")).not.toBeInTheDocument();
    getAssistantStatus.mockResolvedValue(status(true));
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/^On at/)).toBeVisible();
  });
});
