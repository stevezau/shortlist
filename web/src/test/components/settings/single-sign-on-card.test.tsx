import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SingleSignOnCard } from "@/components/settings/single-sign-on-card";
import { UnsavedContext } from "@/components/settings/unsaved";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { SsoSettings } from "@/lib/types";

const { getSession, getSsoSettings, putSsoSettings, connectSso, disconnectSso } = vi.hoisted(() => ({
  getSession: vi.fn(),
  getSsoSettings: vi.fn(),
  putSsoSettings: vi.fn(),
  connectSso: vi.fn(),
  disconnectSso: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { getSession, getSsoSettings, putSsoSettings, connectSso, disconnectSso } };
});

const CALLBACK = "https://shortlist.example.com/api/auth/sso/callback";
const EMPTY: SsoSettings = {
  name: "",
  issuer: "",
  client_id: "",
  has_secret: false,
  callback_url: CALLBACK,
  connected_as: null,
};
const SAVED: SsoSettings = {
  ...EMPTY,
  name: "authentik",
  issuer: "https://auth.example.com/application/o/shortlist/",
  client_id: "shortlist",
  has_secret: true,
};
const CONNECTED: SsoSettings = { ...SAVED, connected_as: "steve" };

const assign = vi.fn();

function Where() {
  const { pathname, search, hash } = useLocation();
  return <p data-testid="address">{`${pathname}${search}${hash}`}</p>;
}

function renderCard(path = "/settings/system", report = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <UnsavedContext.Provider value={report}>
          <SingleSignOnCard />
        </UnsavedContext.Provider>
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const field = (label: string) => screen.getByLabelText(label);

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("location", { ...window.location, assign });
  getSession.mockResolvedValue({ authenticated: true, login_required: true });
  getSsoSettings.mockResolvedValue(EMPTY);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SingleSignOnCard", () => {
  it("saves the provider, then sends the browser there to connect", async () => {
    putSsoSettings.mockResolvedValue(SAVED);
    connectSso.mockResolvedValue({ url: "https://auth.example.com/authorize?x=1" });
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Set up" }));
    await userEvent.type(field("Button name"), "authentik");
    await userEvent.type(field("Provider address"), SAVED.issuer);
    await userEvent.type(field("Client ID"), "shortlist");
    await userEvent.type(field("Client secret"), "s3cret");
    await userEvent.click(screen.getByRole("button", { name: "Save and connect my account" }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://auth.example.com/authorize?x=1"));
    expect(putSsoSettings).toHaveBeenCalledWith({
      name: "authentik",
      issuer: SAVED.issuer,
      client_id: "shortlist",
      client_secret: "s3cret",
    });
  });

  it("holds unsaved changes until they are saved, so going to the provider asks nothing", async () => {
    const report = vi.fn();
    const unsavedAtLeaving: unknown[] = [];
    getSsoSettings.mockResolvedValue(SAVED);
    putSsoSettings.mockResolvedValue(SAVED);
    // As late as a network answers: the page has drawn "saving" by then.
    connectSso.mockImplementation(() => new Promise((done) => setTimeout(() => done({ url: "https://a.test" }), 50)));
    assign.mockImplementationOnce(() => unsavedAtLeaving.push(report.mock.lastCall?.[1]));
    renderCard("/settings/system", report);

    await userEvent.type(await screen.findByLabelText("Client secret"), "new");
    expect(report.mock.lastCall?.[1]).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Save and connect my account" }));

    await waitFor(() => expect(unsavedAtLeaving).toEqual([false]));
    expect(report.mock.lastCall?.[1]).toBe(false);
  });

  it("stays closed until Set up is pressed when nothing is configured", async () => {
    renderCard();

    expect(await screen.findByRole("button", { name: "Set up" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Provider address")).not.toBeInTheDocument();
  });

  it("leaves the secret box empty when one is stored, and sends it blank to keep it", async () => {
    getSsoSettings.mockResolvedValue(SAVED);
    putSsoSettings.mockResolvedValue(SAVED);
    connectSso.mockResolvedValue({ url: "https://auth.example.com/authorize" });
    renderCard();

    expect(await screen.findByLabelText("Client secret")).toHaveValue("");
    expect(field("Client secret")).toHaveAccessibleDescription("A secret is saved. Leave this blank to keep it.");
    expect(field("Provider address")).toHaveValue(SAVED.issuer);
    await userEvent.click(screen.getByRole("button", { name: "Save and connect my account" }));

    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(putSsoSettings).toHaveBeenCalledWith(expect.objectContaining({ client_secret: "" }));
  });

  it("shows why the server refused to save, and goes nowhere", async () => {
    getSsoSettings.mockResolvedValue(SAVED);
    putSsoSettings.mockRejectedValue(new ApiError(422, "Enter the client ID and client secret."));
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Save and connect my account" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the client ID and client secret.");
    expect(connectSso).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it("tries a refused save again with what is in the form now", async () => {
    getSsoSettings.mockResolvedValue(SAVED);
    putSsoSettings.mockRejectedValueOnce(new ApiError(422, "Check the provider address."));
    putSsoSettings.mockReturnValue(new Promise(() => {}));
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Save and connect my account" }));
    await screen.findByRole("alert");
    await userEvent.clear(field("Button name"));
    await userEvent.type(field("Button name"), "Authelia");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(putSsoSettings).toHaveBeenCalledTimes(2));
    expect(putSsoSettings.mock.calls[1]?.[0]).toMatchObject({ name: "Authelia" });
  });

  it("shows why connecting could not start", async () => {
    getSsoSettings.mockResolvedValue(SAVED);
    putSsoSettings.mockResolvedValue(SAVED);
    connectSso.mockRejectedValue(new ApiError(502, "Couldn't reach your provider."));
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Save and connect my account" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't reach your provider.");
    expect(assign).not.toHaveBeenCalled();
  });

  it("shows the callback address read-only with a Copy button", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderCard();

    await user.click(await screen.findByRole("button", { name: "Set up" }));
    expect(field("Callback address")).toHaveValue(CALLBACK);
    expect(field("Callback address")).toHaveAttribute("readonly");
    await user.click(screen.getByRole("button", { name: "Copy" }));

    expect(writeText).toHaveBeenCalledWith(CALLBACK);
  });

  it("offers no Disconnect before an account is connected", async () => {
    getSsoSettings.mockResolvedValue(SAVED);
    renderCard();

    await screen.findByLabelText("Client ID");
    expect(screen.queryByRole("button", { name: "Disconnect" })).not.toBeInTheDocument();
    expect(screen.queryByText(/connected as/i)).not.toBeInTheDocument();
  });

  it("disconnects, keeping the provider filled in", async () => {
    getSsoSettings.mockResolvedValue(CONNECTED);
    disconnectSso.mockResolvedValue(SAVED);
    renderCard("/settings/system?sso=connected");

    expect(await screen.findByText("Connected as steve")).toBeInTheDocument();
    expect(screen.getByText("Your account is connected.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));

    await waitFor(() => expect(screen.queryByText("Connected as steve")).not.toBeInTheDocument());
    expect(screen.queryByText("Your account is connected.")).not.toBeInTheDocument();
    expect(disconnectSso).toHaveBeenCalledOnce();
    expect(field("Client ID")).toHaveValue("shortlist");
  });

  it("shows why disconnecting failed", async () => {
    getSsoSettings.mockResolvedValue(CONNECTED);
    disconnectSso.mockRejectedValue(new ApiError(500, "The server responded with 500"));
    renderCard();

    await userEvent.click(await screen.findByRole("button", { name: "Disconnect" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The server responded with 500");
  });

  it("is read-only when signed in through single sign-on, but can still disconnect", async () => {
    getSession.mockResolvedValue({ authenticated: true, login_required: true, via: "oidc" });
    getSsoSettings.mockResolvedValue(CONNECTED);
    disconnectSso.mockResolvedValue(SAVED);
    renderCard();

    expect(await screen.findByText("Sign in with Plex to change these.")).toBeInTheDocument();
    for (const label of ["Button name", "Provider address", "Client ID", "Client secret"]) {
      expect(field(label)).toHaveAttribute("readonly");
    }
    expect(screen.queryByRole("button", { name: "Save and connect my account" })).not.toBeInTheDocument();
    getSession.mockClear();
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));

    // Disconnecting ends this session, so the app has to ask who is signed in again.
    await waitFor(() => expect(getSession).toHaveBeenCalled());
    expect(disconnectSso).toHaveBeenCalledOnce();
  });

  it.each([
    ["connected", "status", "Your account is connected."],
    ["failed", "alert", "Couldn't connect your account. Check the details and try again."],
  ])("says how connecting went after ?sso=%s, then clears it from the address", async (sso, role, message) => {
    getSsoSettings.mockResolvedValue(sso === "connected" ? CONNECTED : SAVED);
    renderCard(`/settings/system?sso=${sso}#single-sign-on`);

    expect(await screen.findByRole(role)).toHaveTextContent(message);
    await waitFor(() =>
      expect(screen.getByTestId("address")).toHaveTextContent("/settings/system#single-sign-on"),
    );
    expect(screen.getByTestId("address").textContent).not.toContain("sso=");
    expect(screen.getByRole(role)).toHaveTextContent(message);
  });

  it("offers a retry, and no form, when the settings cannot be loaded", async () => {
    getSsoSettings.mockRejectedValue(new Error("network"));
    renderCard();

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the single sign-on settings.");
    expect(screen.queryByLabelText("Client ID")).not.toBeInTheDocument();
    getSsoSettings.mockResolvedValue(SAVED);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByLabelText("Client ID")).toHaveValue("shortlist");
  });
});
