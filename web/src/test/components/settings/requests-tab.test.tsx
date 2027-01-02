import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RequestsTab } from "@/components/settings/requests/requests-tab";
import type { Settings } from "@/lib/types";

const { getTrailerStatus, putSettings, listCollections } = vi.hoisted(() => ({
  getTrailerStatus: vi.fn(),
  putSettings: vi.fn(),
  listCollections: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getTrailerStatus: () => getTrailerStatus(),
    putSettings: (values: Settings) => putSettings(values),
    listCollections: () => listCollections(),
  },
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
  getTrailerStatus.mockReset().mockResolvedValue({ on: false });
  listCollections.mockReset().mockResolvedValue([]);
  putSettings.mockReset().mockImplementation((values: Settings) => Promise.resolve(values));
});
afterEach(() => localStorage.clear());

describe("What counts as strongest", () => {
  const numbers = () => screen.queryByLabelText("Wanted by");
  const open = (autoSend: boolean) =>
    show({ "requests.enabled": true, "requests.auto_send": autoSend }, "/settings/requests#request-titles");

  it("is put away while every title waits", async () => {
    listCollections.mockResolvedValue([{ enabled: true, req_auto_send: null }]);
    open(false);
    expect(await screen.findByText(/^Not used while titles your rows find wait for you\./)).toBeVisible();
    expect(numbers()).toBeNull();
  });

  it("can be set when only a row's own setting sends", async () => {
    listCollections.mockResolvedValue([{ enabled: true, req_auto_send: true }]);
    open(false);
    expect(await screen.findByLabelText("Wanted by")).toBeVisible();
    expect(screen.getByText("A row with Send automatically on sends the titles that reach both numbers.")).toBeVisible();
    expect(screen.queryByText(/^Not used while/)).toBeNull();
  });

  it("doesn't call the numbers unused before the rows are read", () => {
    listCollections.mockReturnValue(new Promise(() => {}));
    open(false);
    expect(screen.getByRole("heading", { name: "What counts as strongest" })).toBeVisible();
    expect(screen.queryByText(/^Not used while/)).toBeNull();
  });

  it("can be set when the rows can't be read, as one may send", async () => {
    listCollections.mockRejectedValue(new Error("nope"));
    open(false);
    expect(await screen.findByLabelText("Wanted by")).toBeVisible();
  });

  it("speaks for every row when they all send", async () => {
    open(true);
    await act(async () => {});
    expect(numbers()).toBeVisible();
    expect(screen.getByText(/^Titles your rows find go without asking you/)).toBeVisible();
  });
});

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
    [true, "wait", "On", "Change", "#watchlist-requests"],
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
    await userEvent.click(screen.getByRole("switch", { name: "Watchlist requests" }));
    await screen.findByRole("button", { name: /try again|retry/i }, { timeout: 5000 });

    await userEvent.click(menu().getByRole("link", { name: "Which titles" }));

    expect(screen.getByRole("button", { name: /try again|retry/i })).toBeVisible();
  });

  it.each([
    ["send_all", 1],
    ["off", 0],
  ])("asks to switch on with a saved Watchlist mode of %s on screen: %i", async (mode, count) => {
    show({ "requests.watchlist_mode": mode }, "/settings/requests#requests");
    expect(screen.queryByRole("radio", { name: "Anything they add" })).toBeNull();

    await userEvent.click(screen.getByRole("switch", { name: "Find missing titles" }));

    expect(screen.queryAllByRole("radio", { name: "Anything they add" })).toHaveLength(count);
  });

  it("shows On or Off beside Email and Titles to ask for, and nothing while the rows are unknown", async () => {
    getTrailerStatus.mockReturnValue(new Promise(() => {}));
    show({ "email.enabled": true }, "/settings/requests#requests");
    expect(menu().getByRole("link", { name: /^Email/ })).toHaveTextContent("EmailOn");
    expect(menu().getByRole("link", { name: /Titles to ask for/ })).toHaveTextContent(/^Titles to ask for$/);
  });

  it("says Titles to ask for is on once it is turned on", async () => {
    getTrailerStatus.mockResolvedValue({ on: true });
    show({}, "/settings/requests#requests");
    await waitFor(() => expect(menu().getByRole("link", { name: /Titles to ask for/ })).toHaveTextContent("On"));
  });

  it("says Off beside Email and Titles to ask for while neither is on", async () => {
    getTrailerStatus.mockResolvedValue({ on: false });
    show({}, "/settings/requests#requests");
    expect(menu().getByRole("link", { name: /^Email/ })).toHaveTextContent("EmailOff");
    await waitFor(() => expect(menu().getByRole("link", { name: /Titles to ask for/ })).toHaveTextContent("Titles to ask forOff"));
  });

  it.each([true, false])("has somewhere to land for Always ask me about these, with auto-send %s", (autoSend) => {
    show({ "requests.enabled": true, "requests.auto_send": autoSend }, "/settings/requests#request-genres");
    expect(heading("Which titles")).toBeVisible();
    const landing = document.querySelectorAll("#request-genres");
    expect(landing).toHaveLength(1);
    expect(landing[0]).toBeVisible();
  });

  it("lists what can be turned on, with its state, and marks the intro read on Set up", async () => {
    show({ "requests.enabled": true, "requests.watchlist_mode": "wait" });
    const intro = within(screen.getByRole("region", { name: "How requests work" }));
    for (const name of ["Find missing titles", "Watchlist requests"])
      expect(intro.getByText(name, { exact: true }).parentElement).toHaveTextContent(`${name} On`);
    expect(screen.queryByText(/Turn this on first/)).toBeNull();
    expect(screen.getByRole("button", { name: "Change Watchlist requests" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Set up Email" }));

    expect(screen.getByLabelText("Email draft")).toBeVisible();
    expect(localStorage.getItem("shortlist.requests.intro-read")).toBe("1");
  });

  /** The ways a title downloads on How it works, as "title, state". */
  const ways = () =>
    within(screen.getByRole("list", { name: "When a title downloads" }))
      .getAllByRole("listitem")
      .map((way) => way.textContent);
  const ON = { "requests.enabled": true, "requests.auto_send": false };

  it.each([
    ["with a server that only sends suggested titles people ask for", { ...ON, "requests.watchlist_mode": "send_suggested" }, [/suggested it.*5 a week.*waits for you\.On$/, /For now they wait for you\.Off$/]],
    ["with anything people ask for going out", { ...ON, "requests.watchlist_mode": "send_all", "requests.watchlist_weekly": 2 }, [/Anything they add, up to 2 a week for each person\.On$/, /Off$/]],
    ["with every request waiting for the owner", { ...ON, "requests.watchlist_mode": "wait" }, [/waits for you under Asked for\.Off$/, /Off$/]],
    ["with the strongest titles going out", { "requests.enabled": true, "requests.auto_send": true }, [/Watchlist requests are off.*Off$/, /wanted by 3 people or more and rated 8 or higher on TMDB.*On$/]],
    ["with Find missing titles off, whatever else is saved", { "requests.auto_send": true, "requests.watchlist_mode": "send_all" }, [/Off$/, /Turn on Find missing titles first\.Off$/]],
      [
      "with a title people ask for that the rows send",
      { "requests.enabled": true, "requests.auto_send": true, "requests.watchlist_mode": "wait" },
      [/under Asked for, unless your rows find it too and the rule below sends it\.Off$/, /On$/],
    ],
  ])("says what downloads %s", async (_, settings, [asked, nobody]) => {
    show(settings);
    await waitFor(() => expect(ways()[2]).toMatch(/O(n|ff)$/));
    const [send, ...rest] = ways();
    expect(send).toBe(
      "requests.enabled" in settings
        ? "When you press SendOn the Requests page.Always"
        : "When you press SendTurn on Find missing titles first.Off",
    );
    expect(rest).toEqual([expect.stringMatching(asked!), expect.stringMatching(nobody!)]);
  });

  it("says titles your rows find go out when only a row's own setting sends them", async () => {
    listCollections.mockResolvedValue([{ enabled: true, req_auto_send: true }]);
    show(ON);
    await waitFor(() => expect(ways()[2]).toMatch(/1 row has its own setting and sends titles without asking you\.On$/));
  });

  it("says neither On nor Off when the rows can't be read", async () => {
    listCollections.mockRejectedValue(new Error("nope"));
    show(ON);
    await waitFor(() => expect(ways()[2]).toMatch(/Couldn’t read your rows, and one may send by its own setting\.$/));
  });

  it("keeps a row's own setting Off while Find missing titles is off", async () => {
    listCollections.mockResolvedValue([{ enabled: true, req_auto_send: true }]);
    show({ "requests.auto_send": false });
    await waitFor(() => expect(listCollections).toHaveBeenCalled());
    await act(async () => {});
    expect(ways()[2]).toMatch(/Turn on Find missing titles first\.Off$/);
  });

  it.each([
    ["off", 1],
    ["wait", 0],
  ])("says suggestions need Watchlist requests, with them %s: %i", (mode, count) => {
    show({ ...ON, "requests.watchlist_mode": mode });
    expect(screen.queryAllByText(/^Once Watchlist requests are on\. The Titles to ask for row/)).toHaveLength(count);
  });

  it.each([
    ["off", 0],
    ["wait", 1],
    ["send_suggested", 1],
    ["send_all", 0],
  ])("says a title people find themselves goes on the Requests page, with Watchlist requests %s: %i", (mode, count) => {
    show({ ...ON, "requests.watchlist_mode": mode });
    expect(screen.queryAllByText(/finds on their own and adds to their Plex Watchlist goes there too/)).toHaveLength(count);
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
