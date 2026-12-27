import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { RowEnableToggle } from "@/components/rows/row-enable-toggle";
import { useCollections } from "@/lib/queries";
import type { Collection } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";

const { listCollections, updateCollection } = vi.hoisted(() => ({
  listCollections: vi.fn(),
  updateCollection: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { listCollections: () => listCollections(), updateCollection: () => updateCollection() },
}));

const OFF = fullCollection({ id: 4, enabled: false });

/** The switch reading its row from the same list the Rows page does. */
function FromList() {
  const rows = useCollections();
  const row = rows.data?.[0];
  return row ? <RowEnableToggle collection={row} showState /> : null;
}

async function renderToggle() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <FromList />
    </QueryClientProvider>,
  );
  return await screen.findByRole("switch");
}

describe("RowEnableToggle beside the editor's title", () => {
  it.each([
    ["a day schedule", { show_days: [1], shown_today: false }, "On, hidden today"],
    ["a season", { seasons: ["christmas"], season_status: { showing: null, next: null } }, "On, between seasons"],
  ] as const)("says why a row on %s isn't on Plex", (_what, patch, words) => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <RowEnableToggle collection={fullCollection(patch as unknown as Partial<Collection>)} showState />
      </QueryClientProvider>,
    );
    expect(screen.getByText(words)).toBeInTheDocument();
  });
});

describe("RowEnableToggle while its change is saving", () => {
  beforeEach(() => {
    // The second read of the list never answers, so what is on screen can only come from the save.
    listCollections.mockReset().mockResolvedValueOnce([OFF]).mockReturnValue(new Promise(() => {}));
    updateCollection.mockReset();
  });

  it("shows the new state at once, takes no second press, and keeps it once saved", async () => {
    let finish: (row: Collection) => void = () => {};
    updateCollection.mockReturnValue(new Promise<Collection>((resolve) => (finish = resolve)));
    const toggle = await renderToggle();

    await userEvent.click(toggle);

    expect(toggle).toBeChecked();
    expect(toggle).toBeDisabled();
    await userEvent.click(toggle);
    expect(updateCollection).toHaveBeenCalledTimes(1);

    finish({ ...OFF, enabled: true });

    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toBeChecked();
  });

  it("goes back to the saved state when the save fails", async () => {
    updateCollection.mockRejectedValue(new Error("no"));
    const toggle = await renderToggle();

    await userEvent.click(toggle);

    expect(await screen.findByText(/This row is still off/)).toBeInTheDocument();
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeEnabled();
  });
});

describe("RowEnableToggle on a trailer row", () => {
  it("says its clips are deleted too", async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <RowEnableToggle collection={fullCollection({ trailer_row: true })} />
      </QueryClientProvider>,
    );
    await userEvent.click(screen.getByRole("switch"));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Trailer clips no other row uses are deleted within 14 days.");
    expect(dialog).not.toHaveTextContent("titles stay in your library");
  });
});
