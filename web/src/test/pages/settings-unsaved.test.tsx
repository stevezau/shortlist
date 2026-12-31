import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { SettingsPage } from "@/pages/settings";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getSettings: () => Promise.resolve({}),
      getRuns: () => Promise.resolve([]),
      getSession: () => Promise.resolve({ via: "plex" }),
      getSsoSettings: () =>
        Promise.resolve({ name: "", issuer: "", client_id: "", has_secret: false, callback_url: "", connected_as: null }),
      testConnection: () => Promise.resolve({ ok: true, message: "ok" }),
      getTrailerStatus: () =>
        Promise.resolve({ on: true, libraries: ["Movies"], films: 0, shows: 0, waiting: 0, preparing: false, last: null }),
    },
  };
});

function renderSettings(at = "/settings/connections") {
  const router = createMemoryRouter(
    [
      { path: "/settings/:tab?", element: <SettingsPage /> },
      { path: "/assistant-access", element: <p>assistant page</p> },
    ],
    { initialEntries: [at] },
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

describe("leaving Settings", () => {
  it("asks first when a connection has unsaved changes, but not between tabs", async () => {
    renderSettings();
    const card = within(await screen.findByTestId("connection-radarr"));
    await userEvent.click(card.getByRole("button", { name: /Set up/ }));
    await userEvent.type(card.getByLabelText("Address"), "http://radarr");

    await userEvent.click(screen.getByRole("tab", { name: "Defaults" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("link", { name: "AI assistants" }));
    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Leave" }));
    expect(await screen.findByText("assistant page")).toBeInTheDocument();
  });

  it.each([
    ["requests#trailers", "First line"],
    ["system", "Provider address"],
  ])("asks first when a form on the %s tab has unsaved changes", async (tab, label) => {
    renderSettings(`/settings/${tab}`);
    if (tab === "system") await userEvent.click(await screen.findByRole("button", { name: "Set up" }));
    await userEvent.type(await screen.findByLabelText(label), "x");

    await userEvent.click(screen.getByRole("link", { name: "AI assistants" }));
    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
  });

  it("stays, with what was typed, when the question is turned down", async () => {
    renderSettings();
    const card = within(await screen.findByTestId("connection-radarr"));
    await userEvent.click(card.getByRole("button", { name: /Set up/ }));
    await userEvent.type(card.getByLabelText("Address"), "http://radarr");

    await userEvent.click(screen.getByRole("link", { name: "AI assistants" }));
    const dialog = await screen.findByRole("dialog", { name: "Leave without saving?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Keep editing" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(card.getByLabelText("Address")).toHaveValue("http://radarr");
    expect(screen.queryByText("assistant page")).not.toBeInTheDocument();
  });

  it("leaves at once with nothing unsaved", async () => {
    renderSettings();
    await userEvent.click(await screen.findByRole("link", { name: "AI assistants" }));
    expect(await screen.findByText("assistant page")).toBeInTheDocument();
  });
});
