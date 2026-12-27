/**
 * The desktop rail folds down to icons, and the footer links are an icon row.
 *
 * Names must not change when the rail folds: a link called "Rows" is still called "Rows" when only its
 * icon shows, so tests and screen readers find the same things in both states.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ActivityPill } from "@/components/layout/activity-pill";
import { AppShell, HelpLinks, SupportLinks } from "@/components/layout/app-shell";
import type * as ApiModule from "@/lib/api";
import type * as SseModule from "@/lib/sse";

const KEY = "shortlist.nav.rail-collapsed";

const { sseHandlers, privacy } = vi.hoisted(() => ({
  sseHandlers: { current: {} as Record<string, (event: never) => void> },
  privacy: { value: null as unknown },
}));

vi.mock("@/lib/sse", async (importOriginal) => {
  const actual = await importOriginal<typeof SseModule>();
  return {
    ...actual,
    useSSE: (handlers: Record<string, (event: never) => void>) => {
      sseHandlers.current = handlers;
    },
  };
});

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  // Imported here: this factory runs before the file's own imports are initialised.
  const { fullCollection } = await import("@/test/support/collection-builders");
  const { versionInfo } = await import("@/test/support/report-builders");
  return {
    ...actual,
    api: {
      ...actual.api,
      getSession: vi.fn<typeof actual.api.getSession>().mockResolvedValue({ authenticated: true, login_required: true, username: "owner" }),
      getVersion: vi.fn<typeof actual.api.getVersion>().mockResolvedValue(versionInfo()),
      getPrivacyStatus: () => Promise.resolve(privacy.value),
      getSettings: vi.fn<typeof actual.api.getSettings>().mockResolvedValue({ "requests.enabled": true }),
      listCollections: vi.fn<typeof actual.api.listCollections>().mockResolvedValue([1, 2, 3].map((id) => fullCollection({ id }))),
      getUsers: vi.fn<typeof actual.api.getUsers>().mockResolvedValue([]),
      listRequestsPage: () => new Promise(() => {}),
      getNotifications: vi.fn<typeof actual.api.getNotifications>().mockResolvedValue({ notifications: [], dismissed: [] }),
    },
  };
});

function renderTree(ui: React.ReactNode) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function renderShell() {
  return renderTree(
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<p>page</p>} />
      </Route>
    </Routes>,
  );
}

beforeEach(() => {
  localStorage.clear();
  privacy.value = null;
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the desktop rail toggle", () => {
  it("starts expanded with the labels showing", async () => {
    renderShell();

    const rows = await screen.findByRole("link", { name: "Rows" });
    expect(rows).toHaveTextContent("Rows");
    expect(screen.getByRole("button", { name: "Collapse sidebar" }).hasAttribute("aria-expanded")).toBe(false);
  });

  it("folds to icons, keeps every name, and remembers the choice", async () => {
    renderShell();

    await userEvent.click(await screen.findByRole("button", { name: "Collapse sidebar" }));

    expect(localStorage.getItem(KEY)).toBe("1");
    const rows = screen.getByRole("link", { name: "Rows" });
    expect(rows.getAttribute("title")).toBe("Rows");
    expect(within(rows).queryByText("Rows")).toBeNull();
    const expand = screen.getByRole("button", { name: "Expand sidebar" });
    expect(expand.hasAttribute("aria-expanded")).toBe(false);
    expect(expand.getAttribute("title")).toBe("Expand sidebar");
  });

  it("unfolds again and clears the stored choice", async () => {
    localStorage.setItem(KEY, "1");
    renderShell();

    await userEvent.click(await screen.findByRole("button", { name: "Expand sidebar" }));

    expect(localStorage.getItem(KEY)).toBeNull();
    expect(screen.getByRole("link", { name: "Rows" })).toHaveTextContent("Rows");
  });

  it("tells fixed elements how wide the sidebar is, so they centre on the page beside it", async () => {
    const { container } = renderShell();
    const width = () =>
      (container.querySelector('[style*="--sidebar-width"]') as HTMLElement).style.getPropertyValue("--sidebar-width");

    expect(width()).toBe("15rem");
    await userEvent.click(await screen.findByRole("button", { name: "Collapse sidebar" }));
    expect(width()).toBe("4rem");
  });

  it("renders folded on the first paint when the choice was stored", () => {
    localStorage.setItem(KEY, "1");
    renderShell();

    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeTruthy();
  });

  it("renders expanded, without throwing, when storage is blocked", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    renderShell();

    await userEvent.click(await screen.findByRole("button", { name: "Collapse sidebar" }));

    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeTruthy();
  });

  it("keeps the attention name and the count badge when folded", async () => {
    privacy.value = { summary: "problem", accounts: [] };
    localStorage.setItem(KEY, "1");
    renderShell();

    expect(await screen.findByRole("link", { name: "Privacy (needs attention)" })).toBeTruthy();
    const rows = screen.getByRole("link", { name: "Rows" });
    await vi.waitFor(() => expect(rows).toHaveTextContent("3"));
  });
});

describe("the activity pill", () => {
  it("folds to a square named by what it says", async () => {
    renderTree(<ActivityPill compact />);

    act(() => {
      sseHandlers.current.onRunUserStage?.({ user: "avery", stage: "history", counts: {} } as never);
    });

    const link = await screen.findByRole("link", { name: /avery/ });
    expect(link.getAttribute("href")).toBe("/runs");
    expect(link.getAttribute("title")).toBe(link.getAttribute("aria-label"));
  });
});

describe("the footer icon row", () => {
  it("puts the three links side by side, each titled with its own name", () => {
    renderTree(
      <div data-testid="row">
        <HelpLinks />
        <SupportLinks />
      </div>,
    );

    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(3);
    for (const link of links) {
      expect(link.getAttribute("title")).toBe(link.getAttribute("aria-label"));
      expect(link.textContent).toBe("");
    }
  });

  it("shares one parent inside the rail", async () => {
    renderShell();

    const names = ["Help & docs", "Star on GitHub", "Buy me a coffee"];
    const parents = await Promise.all(names.map(async (name) => (await screen.findByRole("link", { name })).parentElement));
    expect(new Set(parents).size).toBe(1);
  });
});

describe("Have an issue?", () => {
  it("is a labelled item at the end of the side menu, routed in the app", async () => {
    renderShell();

    const menu = (await screen.findAllByRole("navigation", { name: "Main" }))[0]!;
    const items = within(menu).getAllByRole("link");
    const last = items[items.length - 1]!;
    expect(last).toHaveTextContent("Have an issue?");
    expect(last.getAttribute("href")).toBe("/issue");
    expect(last.querySelector("svg")?.getAttribute("class")).toContain("lucide-circle-question-mark");
  });
});

describe("sign out", () => {
  it("shows in the expanded rail", async () => {
    renderShell();

    expect(await screen.findByRole("button", { name: "Sign out" })).toBeTruthy();
  });

  it("is left out of the folded rail, where its arrow read as Expand sidebar", async () => {
    localStorage.setItem(KEY, "1");
    renderShell();

    await screen.findByRole("link", { name: "Have an issue?" });
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  });
});
