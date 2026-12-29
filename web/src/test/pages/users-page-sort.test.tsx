import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { UsersPage } from "@/pages/users";
import { makeUser } from "@/test/support/user-fixtures";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const person = (id: number, name: string, history_depth: number, last_run_at: string | null) =>
    makeUser({ id, username: name, slug: name, display_name: name, history_depth, last_run_at, enabled: true });
  return {
    ...actual,
    api: {
      // Each order puts a different person first, so no order can pass for another.
      getUsers: () =>
        Promise.resolve([
          person(1, "Casey", 900, "2026-07-01T00:00:00Z"),
          person(2, "Alex", 10, "2026-07-02T00:00:00Z"),
          person(3, "Blair", 50, "2026-07-03T00:00:00Z"),
        ]),
      getPrivacyStatus: () => new Promise(() => {}),
      getSettings: () => new Promise(() => {}),
      listCollections: () => Promise.resolve([]),
      getRequestRowSources: () => new Promise(() => {}),
    },
  };
});

const order = () => screen.getAllByText(/^(Alex|Blair|Casey)$/).map((node) => node.textContent);

describe("UsersPage sorting", () => {
  it("lists people by name, watch history or last run", async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <UsersPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findAllByText("Alex");
    const sort = screen.getByRole("combobox", { name: "Sort users" });
    expect(order()).toEqual(["Alex", "Blair", "Casey"]);

    await userEvent.selectOptions(sort, "Most watch history");
    expect(order()).toEqual(["Casey", "Blair", "Alex"]);

    await userEvent.selectOptions(sort, "Last run");
    expect(order()).toEqual(["Blair", "Alex", "Casey"]);
  });
});
