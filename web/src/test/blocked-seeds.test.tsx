import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BlockedSeedsList } from "@/components/user-detail/blocked-seeds";
import type * as ApiModule from "@/lib/api";
import type { WatchItem } from "@/lib/types";
import { makeUser } from "@/test/user-fixtures";

const { getUserHistory, blockSeed, unblockSeed, searchTitles } = vi.hoisted(
  () => ({
    getUserHistory: vi.fn(),
    blockSeed: vi.fn(),
    unblockSeed: vi.fn(),
    searchTitles: vi.fn(),
  }),
);

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: { getUserHistory, blockSeed, unblockSeed, searchTitles },
  };
});

function watch(patch: Partial<WatchItem> & { title: string }): WatchItem {
  return {
    tmdb_id: 1,
    media_type: "movie",
    watched_at: "2026-07-30T10:00:00Z",
    year: 2024,
    ...patch,
    // Cast while api-schema.d.ts still names the three episode fields the server no longer returns.
  } as WatchItem;
}

function renderList(prefs: Record<string, unknown> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const user = makeUser({ id: 7, username: "sarah", prefs });
  render(
    <QueryClientProvider client={client}>
      <BlockedSeedsList user={user} />
    </QueryClientProvider>,
  );
}

describe("BlockedSeedsList — picking from recent watches", () => {
  beforeEach(() => {
    getUserHistory.mockReset();
    blockSeed.mockReset();
    blockSeed.mockResolvedValue({ blocked_seeds: [] });
    unblockSeed.mockReset();
    searchTitles.mockReset();
  });

  it("offers their recent watches so a block doesn't need a TMDB search", async () => {
    // Blocking is nearly always a reaction to something just watched. Making the owner retype a
    // title Shortlist already knows they watched is busywork — and TMDB search can return a
    // different edition than the one in their library.
    getUserHistory.mockResolvedValue([
      watch({ title: "The Sports Thing", tmdb_id: 11 }),
      watch({ title: "A Kids Film", tmdb_id: 12 }),
    ]);

    renderList();

    await userEvent.click(
      await screen.findByRole("button", { name: /The Sports Thing/ }),
    );

    await waitFor(() =>
      expect(blockSeed).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ tmdbId: 11, title: "The Sports Thing", mediaType: "movie", year: 2024 }),
      ),
    );
  });

  it("leaves the show with a blocked movie's TMDB number blockable", async () => {
    getUserHistory.mockResolvedValue([watch({ title: "The Series", tmdb_id: 11, media_type: "show" })]);

    renderList({ blocked_seeds: [{ tmdb_id: 11, title: "The Film", media_type: "movie" }] });

    expect(await screen.findByRole("button", { name: /The Series/ })).toBeEnabled();
  });

  it("marks an already-blocked watch instead of hiding it", async () => {
    // Hiding it makes a second click look like it did nothing; disabled-and-ticked shows it worked.
    getUserHistory.mockResolvedValue([
      watch({ title: "Already Gone", tmdb_id: 11 }),
    ]);

    renderList({ blocked_seeds: [{ tmdb_id: 11, title: "Already Gone" }] });

    // By title, not by name: the blocked LIST below renders its own "Unblock Already Gone" button,
    // so matching on the text alone finds that one instead of the chip.
    // The reason sits on a wrapper: a disabled button takes no hover, so a title on it is never shown.
    const chip = within(await screen.findByTitle("Already blocked")).getByRole("button");
    expect(chip).toBeDisabled();
    expect(chip).toHaveTextContent("Already Gone");
  });

  it("never offers a watch with no TMDB id — there is nothing a block could key on", async () => {
    getUserHistory.mockResolvedValue([
      watch({ title: "No GUID Here", tmdb_id: null }),
      watch({ title: "Fine One", tmdb_id: 12 }),
    ]);

    renderList();

    expect(
      await screen.findByRole("button", { name: /Fine One/ }),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: /No GUID Here/ })).toBeNull();
  });

  it("shows a handful, not the whole history, with the rest one click away", async () => {
    getUserHistory.mockResolvedValue(
      Array.from({ length: 20 }, (_, i) =>
        watch({ title: `Film ${i}`, tmdb_id: 100 + i }),
      ),
    );

    renderList();

    // A wall of every title they've ever watched is its own kind of useless.
    expect(await screen.findByRole("button", { name: /Film 0/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Film 15/ })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: /Show more/ }));
    expect(screen.getByRole("button", { name: /Film 15/ })).toBeTruthy();
  });
});

describe("BlockedSeedsList when something fails", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    getUserHistory.mockResolvedValue([watch({ title: "The Sports Thing", tmdb_id: 11 })]);
  });

  it("says so, and offers to try again, when a block is refused", async () => {
    blockSeed.mockRejectedValueOnce(new Error("boom")).mockResolvedValue({ blocked_seeds: [] });
    renderList();

    await userEvent.click(await screen.findByRole("button", { name: /The Sports Thing/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("“The Sports Thing” isn’t blocked.");
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t block that title.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(blockSeed).toHaveBeenCalledTimes(2));
    expect(blockSeed).toHaveBeenLastCalledWith(7, expect.objectContaining({ tmdbId: 11 }));
  });

  it("says so when a block from the search is refused", async () => {
    searchTitles.mockResolvedValue([{ tmdb_id: 40, title: "Older Film", media_type: "movie", year: 1999 }]);
    blockSeed.mockRejectedValue(new Error("boom"));
    renderList();

    await userEvent.type(screen.getByLabelText("Search a title to block"), "older");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await userEvent.click(await screen.findByRole("button", { name: "Block" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("“Older Film” isn’t blocked.");
  });

  it("searches again for what is in the box now when a failed search is retried", async () => {
    searchTitles.mockRejectedValueOnce(new Error("boom")).mockResolvedValue([]);
    renderList();

    await userEvent.type(screen.getByLabelText("Search a title to block"), "oldr");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    const retry = await screen.findByRole("button", { name: "Try again" });
    await userEvent.type(screen.getByLabelText("Search a title to block"), "{backspace}er");
    await userEvent.click(retry);

    await waitFor(() => expect(searchTitles).toHaveBeenLastCalledWith("older", "movie"));
  });

  it("says so when an unblock is refused", async () => {
    unblockSeed.mockRejectedValue(new Error("boom"));
    renderList({ blocked_seeds: [{ tmdb_id: 30, title: "Kept Out" }] });

    await userEvent.click(screen.getByRole("button", { name: "Unblock Kept Out" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("“Kept Out” is still blocked.");
    expect(screen.getByRole("alert")).toHaveTextContent("Couldn’t unblock that title.");
  });

  it("says so, with a retry, when the recent watches can't be read", async () => {
    getUserHistory.mockRejectedValue(new Error("boom"));
    renderList();

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.queryByText(/recent watches above/)).not.toBeInTheDocument();
  });

  it("does not point at recent watches when there are none", async () => {
    getUserHistory.mockResolvedValue([]);
    renderList();

    await waitFor(() => expect(getUserHistory).toHaveBeenCalled());
    expect(await screen.findByText(/Search for a title above/)).toBeInTheDocument();
    expect(screen.queryByText(/recent watches above/)).not.toBeInTheDocument();
  });
});

describe("BlockedSeedsList — counting and searching", () => {
  beforeEach(() => vi.resetAllMocks());

  it("shows every recent watch once expanded, as many as the button promised", async () => {
    getUserHistory.mockResolvedValue(
      Array.from({ length: 25 }, (_, i) => watch({ title: `Film ${i}`, tmdb_id: 100 + i })),
    );
    renderList();

    await userEvent.click(await screen.findByRole("button", { name: "Show more (17)" }));

    expect(screen.getAllByRole("button", { name: /^Film \d+/ })).toHaveLength(25);
  });

  it("keeps naming the kind that was searched after the switch is flipped", async () => {
    getUserHistory.mockResolvedValue([]);
    searchTitles.mockResolvedValue([]);
    renderList();

    await userEvent.type(screen.getByLabelText("Search a title to block"), "nothing");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText("TMDB has no film by that name.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "TV" }));

    expect(screen.getByText("TMDB has no film by that name.")).toBeInTheDocument();
    expect(searchTitles).toHaveBeenCalledWith("nothing", "movie");
  });
});

describe("BlockedSeedsList — blocking from the search and unblocking", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    getUserHistory.mockResolvedValue([]);
    blockSeed.mockResolvedValue({ blocked_seeds: [] });
    unblockSeed.mockResolvedValue({ blocked_seeds: [] });
  });

  async function search(term: string) {
    await userEvent.type(screen.getByLabelText("Search a title to block"), term);
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
  }

  it("unblocks the title whose button was pressed", async () => {
    renderList({
      blocked_seeds: [
        { tmdb_id: 30, title: "Kept Out" },
        { tmdb_id: 31, title: "Also Out", media_type: "movie" },
      ],
    });

    await userEvent.click(screen.getByRole("button", { name: "Unblock Also Out" }));

    await waitFor(() => expect(unblockSeed).toHaveBeenCalledWith(7, 31, "movie"));
  });

  it("blocks a search result with everything TMDB said about it", async () => {
    searchTitles.mockResolvedValue([{ tmdb_id: 40, title: "Older Series", media_type: "show", year: 1999 }]);
    renderList();

    await search("older");
    await userEvent.click(await screen.findByRole("button", { name: "Block" }));

    await waitFor(() =>
      expect(blockSeed).toHaveBeenCalledWith(7, {
        tmdbId: 40,
        title: "Older Series",
        mediaType: "show",
        year: 1999,
      }),
    );
  });

  it("does not offer a search result with no TMDB id", async () => {
    searchTitles.mockResolvedValue([
      { tmdb_id: null, title: "No Id Film", media_type: "movie", year: 2001 },
      { tmdb_id: 41, title: "Has Id Film", media_type: "movie", year: 2002 },
    ]);
    renderList();

    await search("film");

    expect(await screen.findByText(/Has Id Film/)).toBeInTheDocument();
    expect(screen.queryByText(/No Id Film/)).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Block" })).toHaveLength(1);
  });
});
