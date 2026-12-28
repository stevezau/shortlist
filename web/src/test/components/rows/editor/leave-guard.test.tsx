import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, type InitialEntry } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RowEditPage } from "@/pages/row-edit";
import { fullCollection } from "@/test/support/collection-builders";

const { createCollection, updateCollection, deleteCollection } = vi.hoisted(() => ({
  createCollection: vi.fn(),
  updateCollection: vi.fn(),
  deleteCollection: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const unread = () => new Promise(() => undefined);
  const own = {
    createCollection,
    updateCollection,
    deleteCollection,
    posterImageUrl: actual.api.posterImageUrl,
    getUsers: () => Promise.resolve([]),
    getSettings: () => Promise.resolve({}),
    listCollections: () => Promise.resolve([fullCollection()]),
    getThemeCapabilities: () => Promise.resolve({ ai: true }),
  };
  const api = new Proxy(own, { get: (target, key) => (key in target ? target[key as keyof typeof target] : unread) });
  return { ...actual, api };
});

function open(path: InitialEntry = "/rows/1") {
  const router = createMemoryRouter(
    [
      { path: "/rows", element: <p>rows list</p> },
      { path: "/login", element: <p>login page</p> },
      { path: "/rows/new/full", element: <RowEditPage /> },
      { path: "/rows/:id", element: <RowEditPage /> },
      { path: "/rows/:id/rename", element: <p>rename screen</p> },
    ],
    { initialEntries: ["/rows", path], initialIndex: 1 },
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const description = () => screen.findByLabelText("Description");
const edit = async () => userEvent.type(await description(), "x");
const rowsLink = () => screen.getByRole("link", { name: "Rows" });
const leaveDialog = () => screen.queryByRole("dialog", { name: "Leave without saving?" });
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

function unloadPrevented(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

async function arrivesAt(text: string) {
  expect(await screen.findByText(text)).toBeInTheDocument();
  expect(leaveDialog()).not.toBeInTheDocument();
}

beforeEach(() => {
  createCollection.mockReset().mockResolvedValue(fullCollection({ id: 9 }));
  updateCollection.mockReset().mockResolvedValue(fullCollection());
  deleteCollection.mockReset().mockResolvedValue({});
});

describe("leaving the row editor with unsaved changes", () => {
  it("holds a link, and Keep editing stays with the edits", async () => {
    const router = open();
    await edit();
    const typed = ((await description()) as HTMLTextAreaElement).value;

    await userEvent.click(rowsLink());

    const dialog = await screen.findByRole("dialog", { name: "Leave without saving?" });
    expect(dialog).toHaveTextContent("Your changes to this row will be lost.");
    expect(within(dialog).getByRole("button", { name: "Keep editing" })).toHaveFocus();
    await press("Keep editing");
    expect(leaveDialog()).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/rows/1");
    expect(await description()).toHaveValue(typed);
  });

  it("goes on Leave", async () => {
    open();
    await edit();

    await userEvent.click(rowsLink());
    await press("Leave");

    await arrivesAt("rows list");
  });

  it("holds the Back button, and Escape keeps editing", async () => {
    const router = open();
    await edit();

    await act(async () => void (await router.navigate(-1)));

    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(leaveDialog()).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/rows/1");
  });

  it("lets a hash or query change on the same page through", async () => {
    const router = open();
    await edit();

    await act(async () => void (await router.navigate("/rows/1?x=1#schedule")));

    expect(router.state.location.hash).toBe("#schedule");
    expect(leaveDialog()).not.toBeInTheDocument();
  });

  it("warns on closing the tab only while something is unsaved", async () => {
    open();
    await description();
    expect(unloadPrevented()).toBe(false);

    await edit();
    expect(unloadPrevented()).toBe(true);

    await press("Discard");
    expect(unloadPrevented()).toBe(false);
  });

  it.each(["/rows/1", "/rows/new/full"])("asks nothing when %s has no edits", async (path) => {
    open(path);
    await description();
    expect(unloadPrevented()).toBe(false);

    await userEvent.click(rowsLink());

    await arrivesAt("rows list");
  });

  it("asks nothing after Discard", async () => {
    open();
    await edit();
    await press("Discard");

    await userEvent.click(rowsLink());

    await arrivesAt("rows list");
  });

  it("asks nothing after Save", async () => {
    open();
    await edit();

    await press("Save changes");

    await arrivesAt("rows list");
  });

  it("holds a new row once it has been edited", async () => {
    open("/rows/new/full");
    await edit();

    await userEvent.click(rowsLink());

    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
  });

  it("holds a new row that only has the short add screen's answers", async () => {
    open({ pathname: "/rows/new/full", state: { name: "Film club", audience: "all", audience_user_ids: [] } });
    await description();

    await userEvent.click(rowsLink());

    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
  });

  it("holds a description typed for the AI, until it is cleared", async () => {
    open("/rows/new/full?template=describe-a-row");
    const brief = await screen.findByLabelText("What should this row be?");
    expect(unloadPrevented()).toBe(false);

    await userEvent.type(brief, "Heist films");
    await userEvent.click(rowsLink());
    expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
    await press("Keep editing");

    await userEvent.clear(brief);
    expect(unloadPrevented()).toBe(false);
  });

  it("lets signing out through, because nothing can be saved after it", async () => {
    const router = open();
    await edit();

    await act(async () => void (await router.navigate("/login")));

    await arrivesAt("login page");
  });

  it("asks nothing after adding a new row", async () => {
    open("/rows/new/full");
    await userEvent.type(await screen.findByLabelText("Name"), "Mine");

    await press("Add row");

    await arrivesAt("rows list");
    expect(createCollection).toHaveBeenCalledTimes(1);
  });

  it("asks nothing after deleting the row", async () => {
    open();
    await edit();

    await press("Delete Hidden Gems");
    await press("Delete row");

    await arrivesAt("rows list");
  });

  it("asks only once when the rename dialog already discarded the edits", async () => {
    open();
    await edit();

    await press("Rename on Plex…");
    const renameDialog = await screen.findByRole("dialog", { name: "Rename on Plex" });
    await userEvent.type(within(renameDialog).getByRole("textbox"), " New");
    await userEvent.click(within(renameDialog).getByRole("button", { name: /^Rename/ }));
    await press("Discard settings and rename");

    await waitFor(() => expect(screen.getByText("rename screen")).toBeInTheDocument());
    expect(leaveDialog()).not.toBeInTheDocument();
  });
});

it.each([
  ["a new row at the top, wherever the last page was", "/rows/new/full", 0],
  ["a saved row where the browser put it", "/rows/1", 500],
])("opens %s", async (_, path, top) => {
  document.documentElement.scrollTop = 500;
  open(path);

  expect(await description()).toBeInTheDocument();
  expect(document.documentElement.scrollTop).toBe(top);
});
