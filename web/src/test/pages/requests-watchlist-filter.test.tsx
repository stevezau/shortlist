import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { RequestPage } from "@/lib/types";
import { RequestsPage } from "@/pages/requests";

const PAGE: RequestPage = {
  items: [],
  total: 0,
  counts: { pending: 3, sent: 0, rejected: 0 },
  people: [],
  languages: [],
  media: { movie: 3, show: 0 },
  on_watchlist: 2,
};

describe("Requests page Watchlist filter", () => {
  it("asks the server for Watchlist titles only, and for everything again", async () => {
    const list = vi.spyOn(api, "listRequestsPage").mockResolvedValue(PAGE);
    vi.spyOn(api, "getSettings").mockResolvedValue({ "requests.enabled": true });
    vi.spyOn(api, "getUsers").mockResolvedValue([]);
    vi.spyOn(api, "getArrStatus").mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off", overseerr: "off" });
    vi.spyOn(api, "getWatchlistStatus").mockResolvedValue({ active: false, read_at: null, feed_checked_at: null, on_schedule_only: [], unread: [] });
    vi.spyOn(api, "listAcquisitionClaims").mockResolvedValue({ items: [], next_offset: null });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <RequestsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const asked = () => list.mock.calls.at(-1)?.[0].watchlist;

    await userEvent.click(await screen.findByText("From a Watchlist (2)"));
    await waitFor(() => expect(asked()).toBe(true));

    await userEvent.click(screen.getByText("All"));
    await waitFor(() => expect(asked()).toBeUndefined());
  });
});
