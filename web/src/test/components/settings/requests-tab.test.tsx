import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RequestsTab } from "@/components/settings/requests/requests-tab";
import type { Settings } from "@/lib/types";

const { getTrailerStatus, putSettings } = vi.hoisted(() => ({ getTrailerStatus: vi.fn(), putSettings: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { getTrailerStatus: () => getTrailerStatus(), putSettings: (values: Settings) => putSettings(values) },
}));
vi.mock("@/components/settings/email-section", () => ({
  EmailSection: () => <input aria-label="Email draft" />,
}));
vi.mock("@/components/settings/trailers-section", () => ({ TrailersSection: () => null }));

function Where() {
  return <output aria-label="Address">{useLocation().hash}</output>;
}

function show(settings: Settings = {}, path = "/settings/requests") {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <RequestsTab settings={settings} />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const menu = () => within(screen.getByRole("navigation", { name: "Requests pages" }));
const heading = (name: string) => screen.queryByRole("heading", { level: 2, name });

beforeEach(() => {
  getTrailerStatus.mockReset().mockResolvedValue({ rows: 0 });
  putSettings.mockReset().mockImplementation((values: Settings) => Promise.resolve(values));
});
afterEach(() => localStorage.clear());

describe("Settings, Requests", () => {
  it("opens on How it works until it is dismissed, then on Basics with focus on its heading", async () => {
    show();
    expect(heading("How requests work")).toBeVisible();
    expect(heading("Basics")).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Got it, start with Basics" }));

    expect(heading("Basics")).toBeVisible();
    await waitFor(() => expect(heading("Basics")).toHaveFocus());
    expect(screen.getByLabelText("Address")).toHaveTextContent("#requests");
    expect(localStorage.getItem("shortlist.requests.intro-read")).toBe("1");
  });

  it("opens on Basics once read, and keeps How it works in the menu without the button", async () => {
    localStorage.setItem("shortlist.requests.intro-read", "1");
    show();
    expect(heading("Basics")).toBeVisible();

    await userEvent.click(menu().getByRole("link", { name: "How it works" }));

    expect(heading("How requests work")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Got it, start with Basics" })).toBeNull();
  });

  it.each([
    ["#email", "Email draft"],
    ["#requests", "Find missing titles"],
  ])("never puts the intro in front of a link to %s", (hash, label) => {
    show({}, `/settings/requests${hash}`);
    expect(heading("How requests work")).toBeNull();
    expect(screen.getByLabelText(label)).toBeVisible();
  });

  it.each([
    ["#request-filing", "Download options"],
    ["#request-language", "Which titles"],
    ["#watchlist-requests", "Basics"],
  ])("opens the page that holds %s", (hash, page) => {
    show({ "requests.enabled": true }, `/settings/requests${hash}`);
    expect(heading(page)).toBeVisible();
    expect(menu().getByRole("link", { name: page })).toHaveAttribute("aria-current", "true");
  });

  it("keeps a half-typed email draft across a move between pages", async () => {
    show({}, "/settings/requests#email");
    await userEvent.type(screen.getByLabelText("Email draft"), "half");
    await userEvent.click(menu().getByRole("link", { name: "Basics" }));
    expect(screen.getByLabelText("Email draft")).not.toBeVisible();
    await userEvent.click(menu().getByRole("link", { name: /Email/ }));
    expect(screen.getByLabelText("Email draft")).toHaveValue("half");
  });

  it("moves the keyboard to the title of the page an in-page link opens", async () => {
    show({ "requests.enabled": true }, "/settings/requests#requests");
    const basics = within(screen.getByRole("region", { name: "Basics" }));

    await userEvent.click(basics.getByRole("link", { name: "Change what counts as strongest" }));

    await waitFor(() => expect(heading("Which titles")).toHaveFocus());
  });

  it("leaves the keyboard on the menu entry that was pressed", async () => {
    show({ "requests.enabled": true }, "/settings/requests#requests");
    await userEvent.click(menu().getByRole("link", { name: "Which titles" }));
    expect(menu().getByRole("link", { name: "Which titles" })).toHaveFocus();
  });

  it.each([
    [false, "wait", "Off", "Set up", "#requests"],
    [true, "off", "Off", "Set up", "#watchlist-requests"],
    [true, "wait", "Ask me first", "Change", "#watchlist-requests"],
  ])("says how Watchlist requests stand with Find missing titles %s and %s", async (findOn, mode, state, action, hash) => {
    show({ "requests.enabled": findOn, "requests.watchlist_mode": mode });
    const button = screen.getByRole("button", { name: `${action} Watchlist requests` });
    expect(within(button.parentElement!).getByText(state)).toBeVisible();

    await userEvent.click(button);

    expect(screen.getByLabelText("Address")).toHaveTextContent(hash);
  });

  it("keeps a failed Watchlist save and its retry on screen after a move to another page", async () => {
    putSettings.mockRejectedValue(new Error("nope"));
    show({ "requests.enabled": true }, "/settings/requests#requests");
    await userEvent.click(screen.getByRole("radio", { name: "Request everything they add" }));
    await screen.findByRole("button", { name: /try again|retry/i }, { timeout: 5000 });

    await userEvent.click(menu().getByRole("link", { name: "Which titles" }));

    expect(screen.getByRole("button", { name: /try again|retry/i })).toBeVisible();
  });

  it.each([
    ["send_all", 1],
    ["off", 0],
  ])("asks to switch on with a saved Watchlist mode of %s on screen: %i", async (mode, count) => {
    show({ "requests.watchlist_mode": mode }, "/settings/requests#requests");
    expect(screen.queryByRole("radio", { name: "Request everything they add" })).toBeNull();

    await userEvent.click(screen.getByRole("switch", { name: "Find missing titles" }));

    expect(screen.queryAllByRole("radio", { name: "Request everything they add" })).toHaveLength(count);
  });

  it("shows On or Off beside Email and Row in Plex, and nothing while the rows are unknown", async () => {
    getTrailerStatus.mockReturnValue(new Promise(() => {}));
    show({ "email.enabled": true }, "/settings/requests#requests");
    expect(menu().getByRole("link", { name: /^Email/ })).toHaveTextContent("EmailOn");
    expect(menu().getByRole("link", { name: /Row in Plex/ })).toHaveTextContent(/^Row in Plex$/);
  });

  it("says Row in Plex is on once a Titles to ask for row is enabled", async () => {
    getTrailerStatus.mockResolvedValue({ rows: 1 });
    show({}, "/settings/requests#requests");
    await waitFor(() => expect(menu().getByRole("link", { name: /Row in Plex/ })).toHaveTextContent("On"));
  });

  it("says Off beside Email and Row in Plex while neither is on", async () => {
    getTrailerStatus.mockResolvedValue({ rows: 0 });
    show({}, "/settings/requests#requests");
    expect(menu().getByRole("link", { name: /^Email/ })).toHaveTextContent("EmailOff");
    await waitFor(() => expect(menu().getByRole("link", { name: /Row in Plex/ })).toHaveTextContent("Row in PlexOff"));
  });

  it.each([true, false])("has somewhere to land for Always ask me about these, with auto-send %s", (autoSend) => {
    show({ "requests.enabled": true, "requests.auto_send": autoSend }, "/settings/requests#request-genres");
    expect(heading("Which titles")).toBeVisible();
    const landing = document.querySelectorAll("#request-genres");
    expect(landing).toHaveLength(1);
    expect(landing[0]).toBeVisible();
    if (!autoSend) expect(landing[0]).toHaveTextContent("“Always ask me about these” aren’t used");
  });

  it("lists what can be turned on, with its state, and marks the intro read on Set up", async () => {
    show({ "requests.enabled": true, "requests.watchlist_mode": "wait" });
    const intro = within(screen.getByRole("region", { name: "How requests work" }));
    expect(intro.getByText("Ask me first")).toBeVisible();
    expect(screen.queryByText(/Turn this on first/)).toBeNull();
    expect(screen.getByRole("button", { name: "Change Watchlist requests" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Set up Email" }));

    expect(screen.getByLabelText("Email draft")).toBeVisible();
    expect(localStorage.getItem("shortlist.requests.intro-read")).toBe("1");
  });

  it.each([
    ["request-titles", "Which titles"],
    ["request-downloads", "Download options"],
  ])("sends %s to Basics while Find missing titles is off", async (hash, page) => {
    show({}, `/settings/requests#${hash}`);
    expect(heading(page)).toBeVisible();
    expect(screen.getByRole("link", { name: "Go to Basics" })).toHaveAttribute("href", "/settings/requests#requests");
  });

  it("warns on Basics when a connected app has no quality or folder to send with", () => {
    show(
      { "requests.enabled": true, "requests.radarr.url": "http://radarr", "requests.radarr.apikey": "•••••" },
      "/settings/requests#requests",
    );
    expect(screen.getByText(/Nothing is sent to Radarr until you choose a quality and folder/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Choose them under Download options" })).toHaveAttribute(
      "href",
      "/settings/requests#request-filing",
    );
  });
});
