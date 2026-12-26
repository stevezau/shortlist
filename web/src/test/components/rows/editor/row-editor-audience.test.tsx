import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { RowEditor } from "@/components/rows/editor/row-editor";
import type * as ApiModule from "@/lib/api";
import { toInput } from "@/lib/rows/collections";
import { fullCollection } from "@/test/support/collection-builders";
import { makeUser } from "@/test/support/user-fixtures";

const updateCollection = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const unread = () => new Promise(() => undefined);
  const api = new Proxy(
    { updateCollection },
    { get: (own, key) => (key in own ? own[key as keyof typeof own] : unread) },
  );
  return { ...actual, api };
});

const users = [
  makeUser({ id: 1, username: "ines", slug: "ines" }),
  makeUser({ id: 2, username: "omar", slug: "omar" }),
];

describe("RowEditor: choosing who gets the row", () => {
  it("saves the person left after one of two picks is removed", async () => {
    updateCollection.mockResolvedValue(fullCollection());
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <RowEditor collection={fullCollection()} users={users} onClose={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    document.querySelectorAll<HTMLDetailsElement>("details[data-settings-group]").forEach((group) => {
      group.open = true;
    });

    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    await userEvent.click(screen.getByRole("switch", { name: "ines" }));
    await userEvent.click(screen.getByRole("switch", { name: "omar" }));
    await userEvent.click(screen.getByRole("switch", { name: "ines" }));
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(updateCollection).toHaveBeenCalledWith(1, {
        ...toInput(fullCollection()),
        audience: "subset",
        audience_user_ids: [2],
      }),
    );
  });
});
