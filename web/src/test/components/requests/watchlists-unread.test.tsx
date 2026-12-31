import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { WatchlistsUnread } from "@/components/requests/watchlists-unread";
import { api } from "@/lib/api";

function renderNote() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <WatchlistsUnread />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

describe("WatchlistsUnread", () => {
  it("names who couldn't be read, and why, once asked", async () => {
    vi.spyOn(api, "getWatchlistStatus").mockResolvedValue({
      active: true,
      read_at: null, feed_checked_at: null, on_schedule_only: [],
      unread: [{ user_id: 1, name: "Alex", why: "not_friend" }],
    });
    renderNote();

    await userEvent.click(await screen.findByRole("button", { name: "See who" }));

    expect(screen.getByText("Alex")).toBeInTheDocument();
    expect(screen.getByText("Not a Plex friend, so their Watchlist can't be read here. Connect Overseerr and have them sign in to it once.")).toBeInTheDocument();
  });

  it("talks about Plex Privacy only when someone's list is hidden", async () => {
    vi.spyOn(api, "getWatchlistStatus").mockResolvedValue({
      active: true,
      read_at: null, feed_checked_at: null, on_schedule_only: [],
      unread: [{ user_id: 1, name: "Alex", why: "not_friend" }],
    });
    renderNote();

    await screen.findByRole("button", { name: "See who" });
    expect(screen.queryByText(/under Privacy/)).toBeNull();
  });
});
