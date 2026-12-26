import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { LoginPage } from "@/pages/login";

const { getSession, getSetupState, startSsoLogin } = vi.hoisted(() => ({
  getSession: vi.fn(),
  getSetupState: vi.fn(),
  startSsoLogin: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getSession, getSetupState, startSsoLogin } };
});

const assign = vi.fn();

function renderPage(path = "/login") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <LoginPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const signedOut = (sso_name: string | null) => ({ authenticated: false, login_required: true, sso_name });

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("location", { ...window.location, assign });
  getSession.mockResolvedValue(signedOut("authentik"));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("LoginPage single sign-on", () => {
  it("sends the browser to the provider from the second button", async () => {
    startSsoLogin.mockResolvedValue({ url: "https://auth.example.com/authorize?x=1" });
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Sign in with authentik" }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://auth.example.com/authorize?x=1"));
    expect(screen.getByRole("button", { name: "Sign in with Plex" })).toBeInTheDocument();
  });

  it("offers only Plex when no account is connected", async () => {
    getSession.mockResolvedValue(signedOut(null));
    renderPage();

    await screen.findByRole("button", { name: "Sign in with Plex" });
    expect(screen.getAllByRole("button")).toHaveLength(1);
  });

  it("shows why single sign-on could not start", async () => {
    startSsoLogin.mockRejectedValue(new ApiError(502, "Single sign-on isn't available. Sign in with Plex instead."));
    renderPage();

    await userEvent.click(await screen.findByRole("button", { name: "Sign in with authentik" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Single sign-on isn't available. Sign in with Plex instead.",
    );
    expect(assign).not.toHaveBeenCalled();
  });

  it.each([
    ["refused", "That account isn't connected to Shortlist. Sign in with Plex instead."],
    ["failed", "Single sign-on didn't work. Try again, or sign in with Plex."],
  ])("explains ?sso=%s", async (sso, message) => {
    renderPage(`/login?sso=${sso}`);

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("says nothing on an ordinary visit", async () => {
    renderPage();

    await screen.findByRole("button", { name: "Sign in with authentik" });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("LoginPage when the setup state cannot be read", () => {
  it("says so and tries again, instead of sending a signed-in owner to setup", async () => {
    getSession.mockResolvedValue({ authenticated: true, login_required: true, sso_name: null });
    getSetupState.mockRejectedValue(new ApiError(500, "The server said no."));
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("The server said no.");
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));

    await waitFor(() => expect(getSetupState).toHaveBeenCalledTimes(2));
  });
});
