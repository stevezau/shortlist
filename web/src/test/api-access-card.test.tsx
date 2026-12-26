import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiAccessCard } from "@/components/settings/api-access-card";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { ApiTokenStatus } from "@/lib/types";

const { getApiToken, createApiToken, revokeApiToken } = vi.hoisted(() => ({
  getApiToken: vi.fn(),
  createApiToken: vi.fn(),
  revokeApiToken: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { getApiToken, createApiToken, revokeApiToken },
  };
});

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <ApiAccessCard />
    </QueryClientProvider>,
  );
}

const OFF: ApiTokenStatus = { enabled: false, created_at: null, token: null, unreadable: false };
const ACTIVE: ApiTokenStatus = {
  enabled: true,
  created_at: "2026-07-19T00:00:00Z",
  token: "shl_secret_value",
  unreadable: false,
};

describe("ApiAccessCard", () => {
  beforeEach(() => {
    getApiToken.mockReset();
    createApiToken.mockReset();
    revokeApiToken.mockReset();
  });

  it("generates a token when none exists, and shows it", async () => {
    getApiToken.mockResolvedValueOnce(OFF).mockResolvedValue(ACTIVE);
    createApiToken.mockResolvedValue({ token: ACTIVE.token, created_at: ACTIVE.created_at });
    renderCard();

    await userEvent.click(
      await screen.findByRole("button", { name: /generate token/i }),
    );
    await userEvent.click(await screen.findByRole("button", { name: /show/i }));

    expect(screen.getByText("shl_secret_value")).toBeInTheDocument();
    expect(createApiToken).toHaveBeenCalledOnce();
  });

  it("replaces the token, without revoking, when the replace is confirmed", async () => {
    getApiToken.mockResolvedValueOnce(ACTIVE).mockResolvedValue({ ...ACTIVE, token: "shl_replacement" });
    createApiToken.mockResolvedValue({ token: "shl_replacement", created_at: ACTIVE.created_at });
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }));
    await userEvent.click(screen.getByRole("button", { name: "Replace token" }));
    await waitFor(() => expect(getApiToken).toHaveBeenCalledTimes(2));
    await userEvent.click(screen.getByRole("button", { name: /show/i }));

    expect(await screen.findByText("shl_replacement")).toBeInTheDocument();
    expect(createApiToken).toHaveBeenCalledOnce();
    expect(revokeApiToken).not.toHaveBeenCalled();
  });

  it("keeps the active token masked until Show is clicked", async () => {
    getApiToken.mockResolvedValue(ACTIVE);
    renderCard();

    // Masked by default: the real value is not on screen.
    expect(
      await screen.findByRole("button", { name: /show/i }),
    ).toBeInTheDocument();
    expect(screen.queryByText("shl_secret_value")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /show/i }));
    expect(screen.getByText("shl_secret_value")).toBeInTheDocument();
    // …and can be hidden again.
    await userEvent.click(screen.getByRole("button", { name: /hide/i }));
    expect(screen.queryByText("shl_secret_value")).not.toBeInTheDocument();
  });

  it("can cancel replacing a token without changing it", async () => {
    getApiToken.mockResolvedValue(ACTIVE);
    renderCard();
    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }));
    expect(createApiToken).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Keep current token" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Regenerate" })).toHaveFocus());
    expect(createApiToken).not.toHaveBeenCalled();
  });

  it("offers regenerate and revoke for an active token", async () => {
    getApiToken.mockResolvedValue(ACTIVE);
    revokeApiToken.mockResolvedValue(OFF);
    renderCard();

    expect(
      await screen.findByRole("button", { name: /regenerate/i }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /revoke/i }));
    expect(revokeApiToken).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toHaveTextContent(/scripts using the current token will stop working/i);
    await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
    await waitFor(() => expect(revokeApiToken).toHaveBeenCalledOnce());
  });
});

describe("ApiAccessCard when the status fetch fails", () => {
  it("does not offer to generate a token it could not check for", async () => {
    // `status.data?.token ?? null` made a failed fetch look exactly like "no token yet", so the card
    // offered Generate — which REPLACES an existing token and invalidates every script using it,
    // presented as first-time setup. Failing closed costs a retry; failing open costs an
    // integration nobody knows they broke.
    getApiToken.mockRejectedValue(new Error("network"));
    renderCard();

    expect(
      await screen.findByText(/couldn.t check whether an api token exists/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /generate token/i }),
    ).not.toBeInTheDocument();
  });

  it("says plainly that nothing was changed, and offers a retry", async () => {
    getApiToken.mockRejectedValue(new Error("network"));
    renderCard();

    expect(
      await screen.findByText(/nothing has been changed/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /try again/i }),
    ).toBeInTheDocument();
  });

  it("says a saved token is unreadable and offers a new one", async () => {
    getApiToken.mockResolvedValue({ ...OFF, unreadable: true });

    renderCard();

    expect(await screen.findByText(/saved token can.t be read/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /generate token/i })).toBeInTheDocument();
  });

  it("still offers Generate when the server says there is no token", async () => {
    getApiToken.mockResolvedValue({
      enabled: false,
      token: null,
      created_at: null,
    } as ApiTokenStatus);
    renderCard();

    expect(
      await screen.findByRole("button", { name: /generate token/i }),
    ).toBeInTheDocument();
  });

  it("shows and copies an example with a full address, so pasting it reaches this server", async () => {
    getApiToken.mockResolvedValue(ACTIVE);
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    renderCard();
    const command = `curl -H "Authorization: Bearer <token>" ${window.location.origin}/api/runs`;

    expect(screen.getByText(command)).toBeInTheDocument();
    const example = screen.getByText(command).parentElement as HTMLElement;
    await userEvent.click(within(example).getByRole("button", { name: /copy/i }));

    expect(writeText).toHaveBeenCalledWith(command);
    vi.unstubAllGlobals();
  });

  it("drops a failed replace's message once the token is revoked, and can try the replace again", async () => {
    getApiToken.mockResolvedValue(ACTIVE);
    createApiToken.mockRejectedValue(new ApiError(500, "The token could not be replaced."));
    revokeApiToken.mockResolvedValue(OFF);
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }));
    await userEvent.click(screen.getByRole("button", { name: "Replace token" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The token could not be replaced.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(createApiToken).toHaveBeenCalledTimes(2));

    getApiToken.mockResolvedValue(OFF);
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));

    expect(await screen.findByRole("button", { name: /generate token/i })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
