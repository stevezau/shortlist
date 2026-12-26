import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import { HistoryMixView } from "@/components/user-detail/history-mix-view";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { useUsers } from "@/lib/queries";
import { makeUser } from "@/test/support/user-fixtures";

const { blockSeed, mixRead, server } = vi.hoisted(() => ({
  blockSeed: vi.fn(),
  mixRead: vi.fn(),
  server: { blocked: [] as { tmdb_id: number; title: string; media_type: "movie" | "show" }[] },
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const item = (tmdb_id: number, title: string) => ({ tmdb_id, title, year: 2000, media_type: "movie" });
  // Like the server: a blocked title is left out of the next read of the mix.
  const kept = (...items: ReturnType<typeof item>[]) =>
    items.filter((i) => !server.blocked.some((b) => b.tmdb_id === i.tmdb_id));
  return {
    ...actual,
    api: {
      getUsers: () => Promise.resolve([makeUser({ prefs: { blocked_seeds: server.blocked } })]),
      getHistoryMix: (...args: unknown[]) => {
        mixRead(...args);
        return Promise.resolve({
          recent: [],
          favourites: kept(item(1, "Alpha")),
          older: kept(item(2, "Beta")),
          favourite_count: 3,
          older_count: 3,
        });
      },
      blockSeed: async () => {
        const result = (await blockSeed()) as { blocked_seeds: typeof server.blocked };
        server.blocked = result.blocked_seeds;
        return result;
      },
      unblockSeed: () => {
        server.blocked = [];
        return Promise.resolve({ blocked_seeds: [] });
      },
    },
  };
});

/** The view as the person page renders it: the person comes from the users list. */
function FromUsers() {
  const user = useUsers().data?.[0];
  return user ? <HistoryMixView user={user} collectionId={3} /> : null;
}

const renderView = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FromUsers />
    </QueryClientProvider>,
  );

const ALPHA = { tmdb_id: 1, title: "Alpha", media_type: "movie" };

beforeEach(() => {
  server.blocked = [];
  blockSeed.mockReset();
});

it("keeps a blocked title listed with its Undo", async () => {
  blockSeed.mockResolvedValue({ blocked_seeds: [ALPHA] });
  renderView();

  await userEvent.click(await screen.findByRole("button", { name: /Block title Alpha/ }));

  expect(await screen.findByRole("button", { name: "Undo Alpha" })).toBeEnabled();
});

it("drops a failed block's message once a later change works", async () => {
  blockSeed
    .mockResolvedValueOnce({ blocked_seeds: [ALPHA] })
    .mockRejectedValueOnce(new ApiError(500, "Database is busy."));
  renderView();
  await userEvent.click(await screen.findByRole("button", { name: /Block title Alpha/ }));
  await userEvent.click(await screen.findByRole("button", { name: /Block title Beta/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Database is busy.");

  await userEvent.click(screen.getByRole("button", { name: "Undo Alpha" }));

  await screen.findByRole("button", { name: /Block title Alpha/ });
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("sends a refused block again when asked", async () => {
  blockSeed.mockRejectedValueOnce(new ApiError(500, "Database is busy.")).mockResolvedValue({ blocked_seeds: [ALPHA] });
  renderView();
  await userEvent.click(await screen.findByRole("button", { name: /Block title Alpha/ }));
  await userEvent.click(await screen.findByRole("button", { name: "Try again" }));

  expect(await screen.findByRole("button", { name: "Undo Alpha" })).toBeEnabled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(blockSeed).toHaveBeenCalledTimes(2);
});

it("asks for the mix of the card's own library", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HistoryMixView user={makeUser()} collectionId={3} sectionKey="7" />
    </QueryClientProvider>,
  );

  await waitFor(() => expect(mixRead).toHaveBeenCalledWith(expect.any(Number), 3, "7"));
});
