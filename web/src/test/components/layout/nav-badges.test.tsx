import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import { NavBody } from "@/components/layout/app-shell";
import type * as ApiModule from "@/lib/api";
import { fullCollection } from "@/test/support/collection-builders";
import { makeUser } from "@/test/support/user-fixtures";

const listCollections = vi.fn<typeof ApiModule.api.listCollections>();
const getUsers = vi.fn<typeof ApiModule.api.getUsers>();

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
      getSettings: vi.fn<typeof ApiModule.api.getSettings>().mockResolvedValue({}),
      listCollections: () => listCollections(),
      getUsers: () => getUsers(),
    },
  };
});

function renderNav() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <NavBody />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  listCollections.mockReset();
  getUsers.mockReset();
  getUsers.mockResolvedValue([]);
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
