import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowDestructiveActions } from "@/components/rows/editor/row-destructive-actions";
import { ApiError } from "@/lib/api";
import type * as ApiModule from "@/lib/api";
import { fullCollection } from "@/test/support/collection-builders";

const cleanupCollection = vi.fn();
const deleteCollection = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  // Only `api` is replaced, so the server's own message reaches the screen as it would.
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      cleanupCollection: (id: number, dryRun: boolean) => cleanupCollection(id, dryRun),
      deleteCollection: (id: number) => deleteCollection(id),
    },
  };
});

function renderActions(props: Partial<{ onDeleted: () => void }> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RowDestructiveActions collection={fullCollection({ id: 7 })} {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RowDestructiveActions", () => {
  beforeEach(() => {
    cleanupCollection.mockReset();
    deleteCollection.mockReset();
    cleanupCollection.mockResolvedValue({ removed: [], message: "Done" });
    deleteCollection.mockResolvedValue({});
  });

  it("previews with a DRY RUN before removing anything from Plex", async () => {
    // The whole safety of this control is that opening it only ever asks Plex what WOULD go. If the
    // first call were the real one, the dialog would have already deleted collections by the time it
    // offered you Cancel.
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }),
    );

    await waitFor(() => expect(cleanupCollection).toHaveBeenCalled());
    expect(cleanupCollection).toHaveBeenCalledWith(7, true);
    expect(cleanupCollection).toHaveBeenCalledTimes(1);
  });

  it("will not offer removal when the dry run says there is nothing there", async () => {
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }),
    );

    expect(await screen.findByText(/Nothing to remove/i)).toBeInTheDocument();
    const confirm = screen
      .getAllByRole("button", { name: "Remove from Plex" })
      .at(-1);
    expect(confirm).toBeDisabled();
  });

  it("previews, THEN removes for real — in that order", async () => {
    // The dry-run test above only proves the FIRST call is a preview. It passes just as happily if
    // the confirm button is also a dry run, which would report success while removing nothing. The
    // ordering assertion is what pins both calls down.
    cleanupCollection.mockResolvedValueOnce({
      removed: ["Sarah / Movies", "Mike / Movies"],
    });
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }),
    );
    expect(
      await screen.findByText(/will remove 2 collections/i),
    ).toBeInTheDocument();

    const confirm = screen
      .getAllByRole("button", { name: "Remove from Plex" })
      .at(-1)!;
    await userEvent.click(confirm);

    await waitFor(() =>
      expect(cleanupCollection.mock.calls).toEqual([
        [7, true],
        [7, false],
      ]),
    );
  });

  it("lets the owner try again when the real removal is refused because Plex is busy", async () => {
    // The endpoint answers 409 while a run or another change holds Plex, having removed nothing. That is
    // a "not now", not a dead end: the reason shows, and the same button retries once Plex is free.
    cleanupCollection
      .mockResolvedValueOnce({ removed: ["Sarah / Movies"] })
      .mockRejectedValueOnce(new ApiError(409, "A run is updating Plex right now"))
      .mockResolvedValueOnce({ removed: ["Sarah / Movies"], message: "Removed 1 collection from Plex." });
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }),
    );
    expect(
      await screen.findByText(/will remove 1 collection/i),
    ).toBeInTheDocument();

    const confirm = () =>
      screen.getAllByRole("button", { name: "Remove from Plex" }).at(-1)!;
    await userEvent.click(confirm());
    expect(await screen.findByRole("alert")).toHaveTextContent("A run is updating Plex right now");
    expect(confirm()).toBeEnabled();

    await userEvent.click(confirm());
    await waitFor(() =>
      expect(cleanupCollection.mock.calls).toEqual([
        [7, true],
        [7, false],
        [7, false],
      ]),
    );
    expect(await screen.findByText("Removed 1 collection from Plex.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove from Plex" })).toBeNull();
  });

  it("stays open until a running removal has answered, then shows how it ended", async () => {
    let fail: (error: Error) => void = () => {};
    cleanupCollection
      .mockResolvedValueOnce({ removed: ["Sarah / Movies"], message: "" })
      .mockReturnValueOnce(new Promise((_resolve, reject) => (fail = reject)));
    renderActions();
    await userEvent.click(screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }));
    await screen.findByText("This will remove 1 collection from Plex.");
    await userEvent.click(screen.getByRole("button", { name: "Remove from Plex" }));

    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    act(() => fail(new ApiError(502, "Removed 1, then Plex stopped answering.")));

    expect(await screen.findByRole("alert")).toHaveTextContent("Removed 1, then Plex stopped answering.");
  });

  it("keeps the real removal disabled when the dry run FAILED", async () => {
    // A failed preview says nothing about what is on the server. Offering the destructive button
    // anyway would remove collections with nobody having seen the diff.
    cleanupCollection.mockRejectedValueOnce(new Error("Plex unreachable"));
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Remove Hidden Gems from Plex/i }),
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "Remove from Plex" }).at(-1),
    ).toBeDisabled();
  });

  it("asks before deleting, and only then calls the API", async () => {
    renderActions();
    await userEvent.click(
      screen.getByRole("button", { name: /Delete Hidden Gems/i }),
    );

    // Opening the confirmation must not itself delete anything.
    expect(deleteCollection).not.toHaveBeenCalled();
    expect(await screen.findByText(/can’t be undone/i)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Delete row" }));
    await waitFor(() => expect(deleteCollection).toHaveBeenCalledWith(7));
  });

  it("does NOT navigate away when the delete fails", async () => {
    // onDeleted takes the owner off the editor. Firing it on failure would bounce them to the rows
    // list with the row still there and the error unmounted before they could read it.
    deleteCollection.mockRejectedValueOnce(new Error("boom"));
    const onDeleted = vi.fn();
    renderActions({ onDeleted });

    await userEvent.click(
      screen.getByRole("button", { name: /Delete Hidden Gems/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Delete row" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Couldn’t delete this row/i,
    );
    expect(onDeleted).not.toHaveBeenCalled();
  });

  it("tells the caller once the row is gone, so the editor can leave the page", async () => {
    const onDeleted = vi.fn();
    renderActions({ onDeleted });

    await userEvent.click(
      screen.getByRole("button", { name: /Delete Hidden Gems/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Delete row" }));

    await waitFor(() => expect(onDeleted).toHaveBeenCalled());
  });
});

describe("Deleting a trailer row", () => {
  it("says its clips are deleted too", async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <RowDestructiveActions collection={fullCollection({ trailer_row: true })} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await userEvent.click(screen.getByRole("button", { name: /^Delete Hidden Gems/ }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Trailer clips no other row uses are deleted within 14 days.");
    expect(dialog).not.toHaveTextContent("titles stay in your library");
  });
});
