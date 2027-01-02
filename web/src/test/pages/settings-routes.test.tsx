import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, Route, RouterProvider, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { searchSettings, SETTINGS_TABS } from "@/components/settings/sections";
import type { Settings } from "@/lib/types";
import { SettingsPage } from "@/pages/settings";

const { getSettings, putSettings } = vi.hoisted(() => ({
  getSettings: vi.fn<() => Promise<Settings>>(),
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSettings: () => getSettings(),
      putSettings: (values: Settings) => putSettings(values),
      getRuns: () => Promise.resolve([]),
      getPlans: () => Promise.resolve({ choices: [], plan: null, sign_in: null }),
      getApiToken: () => Promise.resolve({ active: false, created_at: null, last_used_at: null }),
      getSsoSettings: () =>
        Promise.resolve({ name: "", issuer: "", client_id: "", has_secret: false, callback_url: "", connected_as: null }),
      getAssistantStatus: () => Promise.resolve({ enabled: false, address: null, resource: null, sign_in: false, set_by_container: false, configuration_error: null }),
      testConnection: () => Promise.resolve({ ok: true, message: "ok" }),
      getTrailerStatus: () => Promise.resolve({ on: false, films: 0, shows: 0, preparing: false, removing: false }),
      getTrailerSetup: () => new Promise(() => {}),
      listCollections: () => Promise.resolve([]),
    },
  };
});

function Where() {
  const { pathname, hash } = useLocation();
  return <output aria-label="Address">{`${pathname}${hash}`}</output>;
}

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // A data router, as the app has: the page holds a move away from unsaved changes.
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <>
            <Routes>
              <Route path="/settings/:tab?" element={<SettingsPage />} />
              <Route path="/privacy" element={<p>Privacy page</p>} />
              <Route path="/assistant-access" element={<p>AI assistant connections</p>} />
            </Routes>
            <Where />
          </>
        ),
      },
    ],
    { initialEntries: [path] },
  );
  return render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const address = () => screen.getByLabelText("Address").textContent;
const visible = (node: Element) => node.closest("[hidden]") === null;

beforeEach(() => {
  getSettings.mockReset();
  getSettings.mockResolvedValue({});
  putSettings.mockClear();
  Element.prototype.scrollIntoView = vi.fn();
});

describe("Settings addresses", () => {
  it("fills the page width rather than capping the column", async () => {
    // A ~1000px column left the right third of a 1440px screen empty; pages stay full width.
    const { container } = renderAt("/settings/connections");
    await screen.findByRole("tab", { name: "Connections", selected: true });
    const panels = [...container.querySelectorAll("[data-settings-tab]")];
    expect(panels).toHaveLength(SETTINGS_TABS.length);
    // Only the page and its tab panels: a cap on something inside them, such as a description, is fine.
    for (const element of [container.firstElementChild!, ...panels]) {
      expect([...element.classList].filter((name) => /(^|:)max-w-/.test(name))).toEqual([]);
    }
  });

  it("opens Connections from a bare /settings", async () => {
    renderAt("/settings");
    expect(await screen.findByRole("tab", { name: "Connections", selected: true })).toBeVisible();
    await waitFor(() => expect(address()).toBe("/settings/connections"));
    expect(screen.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
  });

  it.each([
    ["#connections", "connections", "/settings/connections#connections"],
    ["#notifications", "connections", "/settings/connections#notifications"],
    ["#recommendations", "defaults", "/settings/defaults#sources"],
    ["#defaults", "defaults", "/settings/defaults#row-defaults"],
    ["#placement", "defaults", "/settings/defaults#placement"],
    ["#requests", "requests", "/settings/requests#requests"],
    ["#min-history", "defaults", "/settings/defaults#min-history"],
    ["#advanced", "system", "/settings/system#advanced"],
    ["#single-sign-on", "system", "/settings/system#single-sign-on"],
    ["#api-access", "system", "/settings/system#api-access"],
    ["#assistant-access", "connections", "/settings/connections#assistant-access"],
    ["#danger", "system", "/settings/system#danger"],
  ])("lands an old /settings%s link on the right tab, scrolled to it", async (hash, tab, landed) => {
    renderAt(`/settings${hash}`);
    const label = tab[0]!.toUpperCase() + tab.slice(1);
    expect(await screen.findByRole("tab", { name: label, selected: true })).toBeVisible();
    await waitFor(() => expect(address()).toBe(landed));
    const target = document.getElementById(landed.split("#")[1]!);
    expect(target).not.toBeNull();
    expect(visible(target!)).toBe(true);
    await waitFor(() => expect(vi.mocked(Element.prototype.scrollIntoView).mock.instances).toContain(target));
  });

  it.each([
    ["/settings/email", "/settings/requests#email", "email", "Email"],
    ["/settings/ask", "/settings/requests#watchlist-requests", "watchlist-requests", "Basics"],
    ["/settings/ask#email", "/settings/requests#email", "email", "Email"],
    ["/settings/ask#watchlist-requests", "/settings/requests#watchlist-requests", "watchlist-requests", "Basics"],
    ["/settings/ask#trailers", "/settings/requests#trailers", "trailers", "Titles to ask for"],
    ["/settings#requests", "/settings/requests#requests", "requests", "Basics"],
    ["/settings#email", "/settings/requests#email", "email", "Email"],
    ["/settings#watchlist-requests", "/settings/requests#watchlist-requests", "watchlist-requests", "Basics"],
  ])("lands %s on its Requests page, scrolled to it", async (from, landed, id, page) => {
    getSettings.mockResolvedValue({ "requests.enabled": true });
    renderAt(from);
    expect(await screen.findByRole("tab", { name: "Requests", selected: true })).toBeVisible();
    await waitFor(() => expect(address()).toBe(landed));
    expect(screen.getByRole("heading", { level: 2, name: page })).toBeVisible();
    await waitFor(() =>
      expect(vi.mocked(Element.prototype.scrollIntoView).mock.instances).toContain(document.getElementById(id)),
    );
  });

  it("puts an unknown tab back on Connections", async () => {
    renderAt("/settings/bogus");
    expect(await screen.findByRole("tab", { name: "Connections", selected: true })).toBeVisible();
    await waitFor(() => expect(address()).toBe("/settings/connections"));
  });

  it("keeps the webhook switch reachable from #notifications, beside its connection", async () => {
    renderAt("/settings#notifications");
    expect(await screen.findByRole("switch", { name: "Send alerts to a webhook" })).toBeVisible();
    expect(within(document.getElementById("notifications")!).getByTestId("connection-notify")).toBeVisible();
  });

  it("keeps the uninstall link on System", async () => {
    renderAt("/settings#danger");
    expect(await screen.findByRole("link", { name: "Uninstall Shortlist…" })).toHaveAttribute("href", "/settings/uninstall");
  });
});

describe("the tab strip", () => {
  it.each(SETTINGS_TABS.map((tab) => tab.value))("offers AI assistants from the %s header", async (tab) => {
    renderAt(`/settings/${tab}`);
    const link = screen.getByRole("link", { name: "AI assistants" });
    expect(link).toHaveAttribute("href", "/assistant-access");
    await userEvent.click(link);
    expect(address()).toBe("/assistant-access");
  });
  it("switches tabs by address, and keeps an unsaved draft on the tab it left", async () => {
    renderAt("/settings/defaults");
    const name = await screen.findByLabelText("Row name template");
    await userEvent.clear(name);
    await userEvent.type(name, "Tonight");
    await userEvent.click(screen.getByRole("tab", { name: "System" }));
    await waitFor(() => expect(address()).toBe("/settings/system"));
    expect(screen.getByLabelText("Row name template")).not.toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: "Defaults" }));
    expect(screen.getByLabelText("Row name template")).toHaveValue("Tonight");
  });

  it("lists the Defaults sections in a jump list", async () => {
    renderAt("/settings/defaults");
    const jumps = await screen.findByRole("navigation", { name: "Defaults sections" });
    const links = within(jumps).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual([
      "Where picks come from",
      "Refresh & variety",
      "Row defaults",
      "What people are called",
      "Row placement",
    ]);
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/settings/defaults#sources",
      "/settings/defaults#refresh",
      "/settings/defaults#row-defaults",
      "/settings/defaults#names",
      "/settings/defaults#placement",
    ]);
  });
});

describe("one Webhook, and the switch that moved", () => {
  it("shows the Webhook exactly once across every tab", async () => {
    renderAt("/settings/connections");
    await screen.findByRole("tab", { name: "Connections", selected: true });
    let seen = 0;
    for (const { label } of SETTINGS_TABS) {
      await userEvent.click(screen.getByRole("tab", { name: label }));
      seen += screen.queryAllByText("Webhook", { exact: true }).filter(visible).length;
    }
    expect(seen).toBe(1);
  });

  it("no longer offers 'Disabled people see no rows at all' on any tab — it lives on Privacy", async () => {
    renderAt("/settings/system");
    await screen.findByRole("tab", { name: "System", selected: true });
    expect(screen.queryByRole("switch", { name: /disabled people/i, hidden: true })).toBeNull();
    expect(screen.queryByText("Disabled people see no rows at all")).toBeNull();
  });
});

describe("Search settings", () => {
  it("opens AI assistants from an MCP search", async () => {
    renderAt("/settings/connections");
    await userEvent.type(screen.getByRole("combobox", { name: /search settings/i }), "MCP");
    await userEvent.click(screen.getByRole("option", { name: /AI assistants/ }));
    expect(address()).toBe("/assistant-access");
  });
  it("finds a setting on another tab and jumps to it", async () => {
    renderAt("/settings/connections");
    const search = await screen.findByRole("combobox", { name: /search settings/i });
    await userEvent.type(search, "concurrency");
    await userEvent.click(screen.getByRole("option", { name: /People at once/ }));
    await waitFor(() => expect(address()).toBe("/settings/system#run-concurrency"));
    expect(screen.getByRole("tab", { name: "System", selected: true })).toBeVisible();
    expect(search).toHaveValue("");
  });

  it("says 'Disabled people see no rows at all' moved to Privacy, and goes there", async () => {
    renderAt("/settings/connections");
    const search = await screen.findByRole("combobox", { name: /search settings/i });
    await userEvent.type(search, "disabled users");
    const option = screen.getByRole("option", { name: /Disabled people see no rows at all/ });
    expect(option).toHaveTextContent("Moved to Privacy");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(address()).toBe("/privacy"));
  });

  it("is focused by the / key, and Escape clears it", async () => {
    renderAt("/settings/connections");
    const search = await screen.findByRole("combobox", { name: /search settings/i });
    fireEvent.keyDown(document.body, { key: "/" });
    expect(search).toHaveFocus();
    await userEvent.type(search, "plex");
    expect(screen.getAllByRole("option").length).toBeGreaterThan(0);
    await userEvent.keyboard("{Escape}");
    expect(search).toHaveValue("");
    expect(screen.queryByRole("option")).toBeNull();
  });

  it("leaves a / typed into a settings field in that field", async () => {
    renderAt("/settings/connections");
    const card = within(await screen.findByTestId("connection-notify"));
    await userEvent.click(card.getByRole("button", { name: /Set up/ }));
    const field = card.getByLabelText("Address");

    await userEvent.type(field, "http://x");

    expect(field).toHaveValue("http://x");
    expect(field).toHaveFocus();
  });

  it.each([
    { keys: "{ArrowDown}", picked: 1 },
    { keys: "{ArrowUp}", picked: -1 },
  ])("moves through the results with $keys, then Enter opens the highlighted one", async ({ keys, picked }) => {
    renderAt("/settings/connections");
    const search = await screen.findByRole("combobox", { name: /search settings/i });
    await userEvent.type(search, "plex");
    const results = searchSettings("plex").slice(0, screen.getAllByRole("option").length);
    expect(results.length).toBeGreaterThan(2);
    const wanted = results.at(picked)!;
    expect(wanted.to).not.toBe(results[0]!.to);

    await userEvent.keyboard(`${keys}{Enter}`);

    await waitFor(() => expect(address()).toBe(wanted.to));
  });

  it("says when nothing matches", async () => {
    renderAt("/settings/connections");
    const search = await screen.findByRole("combobox", { name: /search settings/i });
    await userEvent.type(search, "zzzz");
    expect(screen.getByText(/No setting matches/)).toBeVisible();
  });
});
