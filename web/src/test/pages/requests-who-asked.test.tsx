import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { RequestPage, RequestsAsked } from "@/lib/types";
import { RequestsPage } from "@/pages/requests";

const PAGE: RequestPage = {
  items: [],
  total: 3,
  counts: { pending: 3, sent: 0, rejected: 0 },
  people: [],
  languages: [],
  media: { movie: 2, show: 1 },
  on_watchlist: 2,
};

const ASKED: RequestsAsked = {
  totals: { shown: 120, added: 14, added_after_shown: 9, in_library: 10, watched: 6 },
  people: [{ user_id: 7, name: "Sarah", shown: 20, added: 4, in_library: 3, watched: 2 }],
  latest: [
    {
      user_id: 7,
      name: "Sarah",
      media: "movie",
      tmdb_id: 1,
      title: "Arrival",
      year: 2016,
      added_at: "2026-09-20T10:00:00+00:00",
      after: "trailer",
      state: "waiting",
      watched: false,
    },
  ],
};

const NOTHING: RequestsAsked = {
  totals: { shown: 0, added: 0, added_after_shown: 0, in_library: 0, watched: 0 },
  people: [],
  latest: [],
};

function renderTab({
  asked = ASKED,
  mode = "wait",
  page = PAGE,
  entry = "/requests?tab=asked",
}: { asked?: RequestsAsked; mode?: string; page?: RequestPage; entry?: string } = {}) {
  vi.spyOn(api, "listRequestsPage").mockResolvedValue(page);
  vi.spyOn(api, "getSettings").mockResolvedValue({ "requests.enabled": true, "requests.watchlist_mode": mode });
  vi.spyOn(api, "getUsers").mockResolvedValue([]);
  vi.spyOn(api, "getArrStatus").mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off", overseerr: "off" });
  vi.spyOn(api, "getWatchlistStatus").mockResolvedValue({ active: false, read_at: null, feed_checked_at: null, on_schedule_only: [], unread: [] });
  vi.spyOn(api, "listAcquisitionClaims").mockResolvedValue({ items: [], next_offset: null });
  const get = vi.spyOn(api, "getRequestsAsked").mockResolvedValue(asked);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <RequestsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return get;
}

/** The text of the element holding this label, with its number. */
const figure = (within_: HTMLElement, label: string) =>
  within(within_).getByText((_, node) => node?.tagName === "SPAN" && !!node.textContent?.startsWith(`${label} `))
    .textContent;

describe("Requests page, Who asked", () => {
  it("lists ten people and the rest on request, so the latest adds stay in reach", async () => {
    const people = Array.from({ length: 12 }, (_, n) => ({ ...ASKED.people[0]!, user_id: n + 1, name: `Person ${n + 1}` }));
    renderTab({ asked: { ...ASKED, people } });

    await screen.findByRole("link", { name: "Person 10" });
    expect(screen.queryByRole("link", { name: "Person 11" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show all 12 people" }));

    expect(screen.getByRole("link", { name: "Person 12" })).toBeVisible();
  });

  it("shows the figures, each person's and the latest adds", async () => {
    const get = renderTab();

    expect(await screen.findByText("9 of the 14 were added after an email or the row in Plex.")).toBeInTheDocument();
    const [people, latest] = screen.getAllByRole("list");
    const totals = screen.getByText("9 of the 14 were added after an email or the row in Plex.").parentElement!;
    expect(figure(totals, "Shown")).toBe("Shown 120");
    expect(figure(totals, "Added to a Watchlist")).toBe("Added to a Watchlist 14");
    expect(figure(totals, "In your library")).toBe("In your library 10");
    expect(figure(totals, "Watched")).toBe("Watched 6");
    expect(within(people!).getByRole("link", { name: "Sarah" })).toHaveAttribute("href", "/users/7");
    expect(figure(people!, "Shown")).toBe("Shown 20");
    expect(within(latest!).getByText("Arrival")).toBeInTheDocument();
    expect(within(latest!).getByText("after seeing it in Plex")).toBeInTheDocument();
    expect(within(latest!).getByText("Waiting")).toBeInTheDocument();
    expect(get).toHaveBeenLastCalledWith(30);
  });

  it("asks for another period", async () => {
    const get = renderTab();

    await userEvent.click(await screen.findByRole("button", { name: "90 days" }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(90));
    await userEvent.click(screen.getByRole("button", { name: "All time" }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith(null));
  });

  it("leaves out what is in the library when it is unknown, and the sentence when nothing followed", async () => {
    renderTab({
      asked: {
        totals: { ...ASKED.totals, in_library: null, added_after_shown: 0 },
        people: [{ ...ASKED.people[0]!, in_library: null }],
        latest: [],
      },
    });

    expect(await screen.findByRole("link", { name: "Sarah" })).toBeInTheDocument();
    expect(screen.queryByText(/In your library/)).not.toBeInTheDocument();
    expect(screen.queryByText(/added after/)).not.toBeInTheDocument();
  });

  it("has none of the inbox's filters or pager", async () => {
    renderTab();
    await screen.findByRole("link", { name: "Sarah" });

    expect(screen.queryByText("From a Watchlist (2)")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("says nobody has added a title yet only for all time", async () => {
    renderTab({ asked: NOTHING });

    expect(await screen.findByText("Nobody added a title to their Plex Watchlist in this time.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All time" }));

    expect(await screen.findByText(/Nobody has added a title yet/)).toBeInTheDocument();
  });

  it("says Watchlists aren't read, with the way to Settings", async () => {
    renderTab({ asked: NOTHING, mode: "off" });

    expect(await screen.findByText(/isn’t reading Watchlists/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings, Requests, Basics" })).toHaveAttribute("href", "/settings/requests#watchlist-requests");
    expect(screen.queryByText(/Nobody has added/)).not.toBeInTheDocument();
  });

  it("is reachable when the inbox is empty", async () => {
    renderTab({
      page: { ...PAGE, total: 0, counts: { pending: 0, sent: 0, rejected: 0 } },
      entry: "/requests",
    });

    await userEvent.click(await screen.findByRole("tab", { name: "Who asked" }));

    expect(await screen.findByRole("link", { name: "Sarah" })).toBeInTheDocument();
  });
});
