import { useQuery } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { UserRowsSection } from "@/components/user-detail/user-row-card";
import type * as ApiModule from "@/lib/api";
import { api, ApiError } from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { RowOverridePatch, User } from "@/lib/types";
import { renderWithProviders } from "@/test/support/render-app";
import { userRow as row } from "@/test/support/user-detail-fixtures";
import { makeUser } from "@/test/support/user-fixtures";

const { getUsers, getUserRows, setUserRowOverride, getHistoryMix, blockSeed, unblockSeed, getSettings } = vi.hoisted(() => ({
  getUsers: vi.fn(),
  getUserRows: vi.fn(),
  setUserRowOverride: vi.fn(),
  getHistoryMix: vi.fn(),
  blockSeed: vi.fn(),
  unblockSeed: vi.fn(),
  getSettings: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      getUsers: () => getUsers(),
      getUserRows: (id: number) => getUserRows(id),
      getHistoryMix: (id: number, collectionId: number) => getHistoryMix(id, collectionId),
      blockSeed: (id: number, seed: unknown) => blockSeed(id, seed),
      unblockSeed: (id: number, tmdbId: number) => unblockSeed(id, tmdbId),
      getSettings: () => getSettings(),
      setUserRowOverride: (
        id: number,
        collectionId: number,
        patch: RowOverridePatch,
      ) => setUserRowOverride(id, collectionId, patch),
    },
  };
});

const USER: User = makeUser({ id: 7, history_depth: 40 });

/** The section as the person page renders it: the person is re-read from the users list. */
function FromUsers() {
  const users = useQuery({ queryKey: queryKeys.users, queryFn: api.getUsers, initialData: [USER] });
  return <UserRowsSection user={users.data[0] ?? USER} />;
}

function renderSection() {
  renderWithProviders(<FromUsers />);
}

const muteSwitch = () =>
  screen.getByRole("switch", {
    name: /Show Picked for You for this person/i,
  });

describe("UserRowCard", () => {
  beforeEach(() => {
    getUsers.mockReset();
    getUsers.mockResolvedValue([USER]);
    getUserRows.mockReset();
    setUserRowOverride.mockReset();
    getHistoryMix.mockReset();
    blockSeed.mockReset();
    unblockSeed.mockReset();
    getSettings.mockReset();
    getSettings.mockResolvedValue({ "llm_web.search_provider": "exa", "curator.provider": "none" });
  });

  it.each([
    ["no_movies", "Nothing yet: sarah hasn’t watched any films, and this row is built from them."],
    ["unknown", "The last run found nothing to put in this row."],
    [null, "No picks yet. Use Run now above, or wait for the next run."],
  ] as const)("says why a row with no titles is empty (%s)", async (empty_reason, text) => {
    getUserRows.mockResolvedValue([row({ empty_reason })]);
    renderSection();

    expect(await screen.findByText(text)).toBeVisible();
  });

  it("names a {user} row as it shows on their Plex, not as the owner calls them", async () => {
    const rows = { ...USER.called.rows, name: "Sal" };
    getUsers.mockResolvedValue([{ ...USER, display_name: "Sarah H", called: { ...USER.called, rows } }]);
    getUserRows.mockResolvedValue([row({ name: "{user}'s picks" })]);
    renderWithProviders(<UserRowsSection user={{ ...USER, display_name: "Sarah H", called: { ...USER.called, rows } }} />);

    expect(await screen.findByRole("switch", { name: "Show Sal's picks for this person" })).toBeInTheDocument();
    expect(screen.getByText("Sal's picks")).toBeVisible();
  });

  it("says which kind of title a row has none of", async () => {
    getUserRows.mockResolvedValue([row({ missing_media: "movie" })]);
    renderSection();

    expect(
      await screen.findByText("No films here: sarah hasn’t watched any films, and this row is built from them."),
    ).toBeVisible();
  });

  it("does not leave the card reading 'muted' when the mute is rejected", async () => {
    getUserRows.mockResolvedValue([row({ muted: false })]);
    setUserRowOverride.mockRejectedValue(
      new ApiError(502, "Plex did not accept the change."),
    );
    renderSection();
    await waitFor(() => expect(muteSwitch()).toBeChecked());

    await userEvent.click(muteSwitch());

    // The card is a privacy claim. If the PUT failed, the row is STILL delivered to this person,
    // so the card must not dim, say "Off for them", or leave the switch off.
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /still showing for this person/i,
    );
    expect(screen.queryByText("Off for them")).toBeNull();
    await waitFor(() => expect(muteSwitch()).toBeChecked());
  });

  it("shows the row as muted once the server has actually accepted it", async () => {
    getUserRows.mockResolvedValueOnce([row({ muted: false })]);
    getUserRows.mockResolvedValue([row({ muted: true })]);
    setUserRowOverride.mockResolvedValue({});
    renderSection();
    await waitFor(() => expect(muteSwitch()).toBeChecked());

    await userEvent.click(muteSwitch());

    expect(await screen.findByText("Off for them")).toBeTruthy();
    expect(setUserRowOverride).toHaveBeenCalledWith(7, 3, { muted: true });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("auto-saves the customization drawer — there is no Save button to miss", async () => {
    getUserRows.mockResolvedValue([row()]);
    setUserRowOverride.mockResolvedValue({});
    renderSection();

    await userEvent.click(
      await screen.findByRole("button", { name: /Customize for this person/i }),
    );
    expect(screen.queryByRole("button", { name: /^Save$/ })).toBeNull();

    await userEvent.click(
      screen.getByRole("switch", { name: /Custom row size/i }),
    );
    const sizeInput = screen.getByLabelText(/Titles for this person/i);
    await userEvent.clear(sizeInput);
    await userEvent.type(sizeInput, "20");
    await userEvent.tab(); // blur commits the typed size

    // Collapsing the drawer used to throw this away; it now persists on its own.
    //
    // The wait has to be for the TYPED value, not for "saved at all". The drawer auto-saves on a
    // debounce, so turning the switch on already queues a save carrying the row's existing size —
    // and waiting on `toHaveBeenCalled()` resolved against THAT one, then read `.at(-1)` and found
    // 15 where the test wanted 20. It passed whenever the debounce had caught up and failed when
    // the machine was busy. Waiting on the value cannot resolve early.
    await waitFor(() => {
      const latest = setUserRowOverride.mock.calls.at(-1);
      expect(latest?.[2]).toMatchObject({ row_size: 20 });
    });
    const call = setUserRowOverride.mock.calls.at(-1);
    expect(call?.[1]).toBe(3);
    // The drawer must never carry the mute flag — that would let a stale switch value ride along.
    expect(call?.[2]).not.toHaveProperty("muted");
  });

  it("saves a per-person watch-history depth, and clears it back to the row default", async () => {
    // A row starting on its own depth (10). Turning the switch on reveals the box; typing a value
    // saves it as this person's override; turning the switch off sends null to inherit the row again.
    getUserRows.mockResolvedValue([row({ recent_count: 10 })]);
    setUserRowOverride.mockResolvedValue({});
    renderSection();

    await userEvent.click(
      await screen.findByRole("button", { name: /Customize for this person/i }),
    );
    // No box until the owner asks for a custom depth — the row default is in force.
    expect(
      screen.queryByLabelText(/Recent watches for this person/i),
    ).toBeNull();

    await userEvent.click(
      screen.getByRole("switch", { name: /Custom watch-history depth/i }),
    );
    const depth = screen.getByLabelText(/Recent watches for this person/i);
    await userEvent.clear(depth);
    await userEvent.type(depth, "5");
    await userEvent.tab();

    await waitFor(() =>
      expect(setUserRowOverride.mock.calls.at(-1)?.[2]).toMatchObject({
        recent_count: 5,
      }),
    );

    // Switching it back off clears the override (null) so the row's own depth applies again.
    await userEvent.click(
      screen.getByRole("switch", { name: /Custom watch-history depth/i }),
    );
    await waitFor(() =>
      expect(setUserRowOverride.mock.calls.at(-1)?.[2]).toMatchObject({
        recent_count: null,
      }),
    );
  });

  it("opens the depth box pre-filled when the person already has a saved override", async () => {
    // A stored recent_count override must show its value, not silently sit behind the "default" switch.
    getUserRows.mockResolvedValue([
      row({ recent_count: 10, override: { row_size: null, recent_count: 3, favourite_count: null, older_count: null } }),
    ]);
    setUserRowOverride.mockResolvedValue({});
    renderSection();

    await userEvent.click(
      await screen.findByRole("button", { name: /Customize for this person/i }),
    );
    const depth = screen.getByLabelText(
      /Recent watches for this person/i,
    ) as HTMLInputElement;
    expect(depth.value).toBe("3");
  });

  it("offers a retry when a customization auto-save fails, instead of stranding the edit", async () => {
    getUserRows.mockResolvedValue([row()]);
    setUserRowOverride.mockRejectedValue(
      new ApiError(500, "Database is busy."),
    );
    renderSection();

    await userEvent.click(
      await screen.findByRole("button", { name: /Customize for this person/i }),
    );
    await userEvent.click(
      screen.getByRole("switch", { name: /Custom row size/i }),
    );
    const sizeInput = screen.getByLabelText(/Titles for this person/i);
    await userEvent.clear(sizeInput);
    await userEvent.type(sizeInput, "10");
    await userEvent.tab(); // blur commits the typed size

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Database is busy/i,
    );
    setUserRowOverride.mockResolvedValue({});
    await userEvent.click(screen.getByRole("button", { name: /Try again/i }));

    await waitFor(() =>
      expect(setUserRowOverride.mock.calls.at(-1)?.[2]).toMatchObject({
        row_size: 10,
      }),
    );
  });

  it("lets one person have as many titles as the row can hold", async () => {
    getUserRows.mockResolvedValue([
      row({ size: 20, max_size: 200, override: { row_size: 120, recent_count: null, favourite_count: null, older_count: null } }),
    ]);
    renderSection();

    await userEvent.click(await screen.findByRole("button", { name: /Customize for this person/i }));

    expect(screen.getByLabelText(/Titles for this person/i)).toHaveValue(120);
    expect(screen.getByText("5 to 200 titles.")).toBeInTheDocument();
  });

  it("keeps the other library's saved size when this library's card is edited", async () => {
    // One movies-and-shows row delivers to two libraries: two cards, one override on the server.
    let override = row().override;
    getUserRows.mockImplementation(async () => [
      row({ library: "Movies", section_key: "1", override }),
      row({ library: "TV Shows", section_key: "2", override }),
    ]);
    setUserRowOverride.mockImplementation(async (_id: number, _collection: number, patch: RowOverridePatch) => {
      override = { ...override, ...patch };
      return {};
    });
    renderSection();
    const [movies, shows] = await screen.findAllByRole("button", { name: /Customize for this person/i });
    await userEvent.click(movies!);
    await userEvent.click(shows!);
    const [moviesSize] = screen.getAllByRole("switch", { name: /Custom row size for this person/i });

    await userEvent.click(moviesSize!);
    await waitFor(() => expect(setUserRowOverride).toHaveBeenCalledWith(7, 3, { row_size: 15 }), { timeout: 3000 });
    // The second card shows what the first saved, without being reloaded.
    await waitFor(() => {
      for (const sizeSwitch of screen.getAllByRole("switch", { name: /Custom row size for this person/i })) {
        expect(sizeSwitch).toBeChecked();
      }
    });
    const depthSwitches = screen.getAllByRole("switch", { name: /Custom watch-history depth for this person/i });
    await userEvent.click(depthSwitches[1]!);

    await waitFor(() => expect(setUserRowOverride).toHaveBeenCalledTimes(2), { timeout: 3000 });
    expect(setUserRowOverride).toHaveBeenLastCalledWith(7, 3, { recent_count: 10 });
  });

  // The ceiling alone, above a list of fewer delivered titles, reads as one number disagreeing with itself.
  it("says what was delivered out of what the row allows, not just the ceiling", async () => {
    getUserRows.mockResolvedValue([
      row({
        size: 15,
        picks: Array.from({ length: 10 }, (_, i) => ({
          rank: i + 1,
          title: `Title ${i + 1}`,
          reason: "why",
          rating_key: 0,
          media_type: "movie",
          collection_slug: "picked",
          library: "",
          section_key: "",
          seed_title: null,
          sources: [],
          affinity: 1,
          year: null,
          rating: null,
        })),
      }),
    ]);
    renderSection();

    expect(await screen.findByText(/10 of 15 titles/)).toBeInTheDocument();
    expect(screen.queryByText(/^15 titles/)).toBeNull();
  });

  it("says 'up to' when there is nothing delivered to count", async () => {
    // A ceiling is all there is to report before the first run, and "0 of 15" would read as a
    // failure rather than as "not built yet".
    getUserRows.mockResolvedValue([row({ size: 15, picks: [] })]);
    renderSection();

    expect(await screen.findByText(/up to 15 titles/)).toBeInTheDocument();
  });

  it("never prints a delivered count larger than the size it is out of", async () => {
    // `picks` is from the LAST RUN, `size` is the setting as it stands now — so lowering someone's
    // row size from 15 to 5 refetches this card straight away and would read "15 of 5 titles"
    // until the next run rebuilt the row. The ceiling alone is the honest reading there.
    getUserRows.mockResolvedValue([
      row({
        size: 5,
        picks: Array.from({ length: 15 }, (_, i) => ({
          rank: i + 1,
          title: `Title ${i + 1}`,
          reason: "why",
          rating_key: 0,
          media_type: "movie",
          collection_slug: "picked",
          library: "",
          section_key: "",
          seed_title: null,
          sources: [],
          affinity: 1,
          year: null,
          rating: null,
        })),
      }),
    ]);
    renderSection();

    expect(await screen.findByText(/up to 5 titles/)).toBeInTheDocument();
    expect(screen.queryByText(/15 of 5/)).toBeNull();
  });
});

describe("UserRowCard — history mix", () => {
  const MIX = {
    recent: Array.from({ length: 7 }, (_, i) => ({
      title: `Recent ${i + 1}`,
      year: 2024,
      media_type: "movie",
      tmdb_id: 100 + i,
    })),
    favourites: [{ title: "Heat", year: 1995, media_type: "movie", tmdb_id: 949 }],
    older: [{ title: "Alien", year: 1979, media_type: "movie", tmdb_id: 348 }],
    favourite_count: 3,
    older_count: 3,
  };

  beforeEach(() => {
    getUsers.mockReset();
    getUsers.mockResolvedValue([USER]);
    getUserRows.mockReset();
    setUserRowOverride.mockReset();
    getHistoryMix.mockReset();
    blockSeed.mockReset();
    unblockSeed.mockReset();
    getSettings.mockReset();
    getSettings.mockResolvedValue({ "llm_web.search_provider": "exa", "curator.provider": "none" });
    setUserRowOverride.mockResolvedValue({});
  });

  it("offers no mix button while the effective counts are both zero", async () => {
    getUserRows.mockResolvedValue([row()]);
    renderSection();
    await screen.findByText("Picked for You");
    expect(screen.queryByRole("button", { name: /this week.s mix/i })).toBeNull();
  });

  it("fetches the mix only when asked, and shows three lists with the recent one cut at 5", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    getHistoryMix.mockResolvedValue(MIX);
    renderSection();

    await userEvent.click(await screen.findByRole("button", { name: /Show this week.s mix/i }));
    expect(await screen.findByText("Heat (1995)")).toBeInTheDocument();
    expect(getHistoryMix).toHaveBeenCalledWith(7, 3);
    expect(screen.getByText("Recent 5 (2024)")).toBeInTheDocument();
    expect(screen.queryByText("Recent 6 (2024)")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "+2 more" }));
    expect(screen.getByText("Recent 7 (2024)")).toBeInTheDocument();
    expect(screen.getByText("Alien (1979)")).toBeInTheDocument();
  });

  it("does not fetch before the button is pressed", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    renderSection();
    await screen.findByRole("button", { name: /Show this week.s mix/i });
    expect(getHistoryMix).not.toHaveBeenCalled();
  });

  it("blocks a favourite with Block title, then offers Undo that unblocks it", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    getHistoryMix.mockResolvedValueOnce(MIX).mockResolvedValue({ ...MIX, favourites: [] });
    const heat = { tmdb_id: 949, title: "Heat", media_type: "movie", year: 1995 };
    blockSeed.mockImplementation(() => {
      getUsers.mockResolvedValue([{ ...USER, prefs: { blocked_seeds: [heat] } }]);
      return Promise.resolve({ blocked_seeds: [heat] });
    });
    unblockSeed.mockImplementation(() => {
      getUsers.mockResolvedValue([USER]);
      return Promise.resolve({ blocked_seeds: [] });
    });
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /Show this week.s mix/i }));

    await userEvent.click(await screen.findByRole("button", { name: /Block title Heat/ }));
    expect(blockSeed).toHaveBeenCalledWith(7, expect.objectContaining({ tmdbId: 949, title: "Heat" }));
    await userEvent.click(await screen.findByRole("button", { name: /Undo Heat/ }));
    expect(unblockSeed).toHaveBeenCalledWith(7, 949);
    expect(await screen.findByRole("button", { name: /Block title Heat/ })).toBeInTheDocument();
  });

  it("shows a failed block inline", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    getHistoryMix.mockResolvedValue(MIX);
    blockSeed.mockRejectedValue(new ApiError(500, "Database is busy."));
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /Show this week.s mix/i }));
    await userEvent.click(await screen.findByRole("button", { name: /Block title Heat/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Database is busy/);
  });

  it("shows a failed read inline rather than a blank", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    getHistoryMix.mockRejectedValue(new ApiError(502, "Plex could not be reached."));
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /Show this week.s mix/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Plex could not be reached/);
  });

  it("saves a person's own mix, and clears it back to the row default", async () => {
    getUserRows.mockResolvedValue([row({ favourite_count: 3, older_count: 3 })]);
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /Customize for this person/i }));

    expect(screen.getByRole("button", { name: /Row default \(A little older\)/ })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Deep" }));
    await waitFor(() =>
      expect(setUserRowOverride.mock.calls.at(-1)?.[2]).toMatchObject({ favourite_count: 10, older_count: 10 }),
    );

    await userEvent.click(screen.getByRole("button", { name: /Row default/ }));
    await waitFor(() =>
      expect(setUserRowOverride.mock.calls.at(-1)?.[2]).toMatchObject({ favourite_count: null, older_count: null }),
    );
  });

  it("names the configured search setup under the field", async () => {
    getUserRows.mockResolvedValue([row()]);
    renderSection();
    await userEvent.click(await screen.findByRole("button", { name: /Customize for this person/i }));
    expect(await screen.findByText(/adds one Exa search \(cached a week\)\.$/)).toBeInTheDocument();
  });
});
