import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { HistoryMixView } from "@/components/user-detail/history-mix-view";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import { makeUser } from "@/test/user-fixtures";

const { blockSeed } = vi.hoisted(() => ({ blockSeed: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const item = (tmdb_id: number, title: string) => ({ tmdb_id, title, year: 2000, media_type: "movie" });
  return {
    ...actual,
    api: {
      getHistoryMix: () =>
        Promise.resolve({
          recent: [],
          favourites: [item(1, "Alpha")],
          older: [item(2, "Beta")],
          favourite_count: 3,
          older_count: 3,
        }),
      blockSeed: () => blockSeed(),
      unblockSeed: () => Promise.resolve({ blocked_seeds: [] }),
    },
  };
});

it("drops a failed block's message once a later change works", async () => {
  blockSeed
    .mockResolvedValueOnce({ blocked_seeds: [{ tmdb_id: 1, title: "Alpha" }] })
    .mockRejectedValueOnce(new ApiError(500, "Database is busy."));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HistoryMixView user={makeUser()} collectionId={3} />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: /Block title Alpha/ }));
  await userEvent.click(await screen.findByRole("button", { name: /Block title Beta/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Database is busy.");

  await userEvent.click(screen.getByRole("button", { name: "Undo Alpha" }));

  await screen.findByRole("button", { name: /Block title Alpha/ });
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("sends a refused block again when asked, and shows it as blocked", async () => {
  blockSeed
    .mockReset()
    .mockRejectedValueOnce(new ApiError(500, "Database is busy."))
    .mockResolvedValue({ blocked_seeds: [{ tmdb_id: 1, title: "Alpha" }] });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <HistoryMixView user={makeUser()} collectionId={3} />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: /Block title Alpha/ }));
  await userEvent.click(await screen.findByRole("button", { name: "Try again" }));

  expect(await screen.findByRole("button", { name: "Undo Alpha" })).toBeInTheDocument();
  expect(blockSeed).toHaveBeenCalledTimes(2);
});
