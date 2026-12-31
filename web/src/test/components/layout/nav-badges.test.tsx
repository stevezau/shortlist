import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import { NavBody } from "@/components/layout/app-shell";
import type * as ApiModule from "@/lib/api";
import { requestCounts } from "@/test/support/request-counts";
import type { RequestPage } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";
import { FakeEventSource } from "@/test/support/fake-event-source";
import { makeUser } from "@/test/support/user-fixtures";

const listCollections = vi.fn<typeof ApiModule.api.listCollections>();
const getUsers = vi.fn<typeof ApiModule.api.getUsers>();
const getSettings = vi.fn<typeof ApiModule.api.getSettings>();
const listRequestsPage = vi.fn<typeof ApiModule.api.listRequestsPage>();

vi.stubGlobal("EventSource", FakeEventSource);

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const { versionInfo } = await import("@/test/support/report-builders");
  return {
    ...actual,
    api: {
      ...actual.api,
      getSession: vi.fn<typeof ApiModule.api.getSession>().mockResolvedValue({ authenticated: true, login_required: true, username: "owner", sso_name: null }),
      getVersion: vi.fn<typeof ApiModule.api.getVersion>().mockResolvedValue(versionInfo()),
      // Never answers: these tests are not about the privacy count.
      getPrivacyStatus: vi.fn<typeof ApiModule.api.getPrivacyStatus>(() => new Promise(() => {})),
      getSettings: () => getSettings(),
      listCollections: () => listCollections(),
      getUsers: () => getUsers(),
      listRequestsPage: (params: Parameters<typeof ApiModule.api.listRequestsPage>[0]) => listRequestsPage(params),
    },
  };
});

function requestPage(pending: number): RequestPage {
  return {
    items: [],
    total: pending,
    counts: requestCounts({ needs_you: pending, pending: 40, sent: 5, rejected: 2 }),
    media: { movie: 0, show: 0 },
    people: [],
    languages: [],
  };
}

function renderNav(collapsed = false) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <NavBody collapsed={collapsed} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  listCollections.mockReset();
  getUsers.mockReset();
  getUsers.mockResolvedValue([]);
  getSettings.mockReset().mockResolvedValue({ "requests.enabled": true });
  listRequestsPage.mockReset().mockResolvedValue(requestPage(0));
});

it("shows the Rows count on first render without visiting the Rows page", async () => {
  listCollections.mockResolvedValue([1, 2, 3].map((id) => fullCollection({ id })));

  renderNav();

  await vi.waitFor(() => expect(screen.getByRole("link", { name: /^Rows/ })).toHaveTextContent("Rows3"));
  expect(listCollections).toHaveBeenCalledTimes(1);
});

it("shows no Rows count while the collections request is pending", () => {
  listCollections.mockReturnValue(new Promise(() => {}));

  renderNav();

  expect(screen.getByRole("link", { name: /^Rows/ })).toHaveTextContent(/^Rows$/);
});

it("shows the Users count on first render without visiting the Users page", async () => {
  listCollections.mockResolvedValue([]);
  getUsers.mockResolvedValue([1, 2].map((id) => makeUser({ id })));

  renderNav();

  await vi.waitFor(() => expect(screen.getByRole("link", { name: /^Users/ })).toHaveTextContent("Users2"));
  expect(getUsers).toHaveBeenCalledTimes(1);
});

it.each([false, true])("says how many requests are awaiting approval (collapsed: %s)", async (collapsed) => {
  listCollections.mockResolvedValue([]);
  listRequestsPage.mockResolvedValue(requestPage(33));

  renderNav(collapsed);

  const link = await screen.findByRole("link", { name: "Requests (33 awaiting approval)" });
  expect(link).toHaveTextContent(collapsed ? /^33$/ : /^Requests33$/);
  expect(listRequestsPage).toHaveBeenCalledWith({ status: "pending", limit: 1 });
});

it.each([
  ["nothing is waiting", 0, true, "Requests"],
  ["requests are off", 33, false, "Requests (off)"],
])("shows no Requests count when %s", async (_, pending, enabled, name) => {
  listCollections.mockResolvedValue([1, 2, 3].map((id) => fullCollection({ id })));
  getSettings.mockResolvedValue({ "requests.enabled": enabled });
  listRequestsPage.mockResolvedValue(requestPage(pending));

  renderNav();

  await vi.waitFor(() => expect(screen.getByRole("link", { name: /^Rows/ })).toHaveTextContent("Rows3"));
  expect(await screen.findByRole("link", { name })).toHaveTextContent(/^Requests$/);
});

it("counts again when a run finishes", async () => {
  listCollections.mockResolvedValue([]);
  listRequestsPage.mockResolvedValue(requestPage(4));
  renderNav();
  await screen.findByRole("link", { name: "Requests (4 awaiting approval)" });

  listRequestsPage.mockResolvedValue(requestPage(9));
  act(() => FakeEventSource.instances.at(-1)?.emit("run.finished", { run_id: 14, status: "ok" }));

  expect(await screen.findByRole("link", { name: "Requests (9 awaiting approval)" })).toBeInTheDocument();
});
