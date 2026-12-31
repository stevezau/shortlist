import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { RequestCandidate, RequestPage } from "@/lib/types";
import { RequestsPage } from "@/pages/requests";
import { requestCounts } from "@/test/support/request-counts";

const TITLE: RequestCandidate = {
  id: 1,
  tmdb_id: 100,
  media_type: "movie",
  title: "Heat",
  year: 1995,
  imdb_id: "",
  language: "",
  poster_path: "",
  overview: "",
  rating: 8.3,
  vote_count: 5000,
  demand: 4,
  tags: [],
  wanters: ["ann", "ben", "cat", "dan"],
  why: [],
  status: "suggested",
  detail: "",
  held_by: "",
  waiting_reason: "",
  sent_via: null,
  excluded: false,
  arr_slug: null,
  updated_at: null,
  in_rows: ["Ann", "Ben", "Cat", "Dan"],
  emailed: [],
};

function renderPage({
  asked = [],
  suggested = [],
  mode = "wait",
  entry = "/requests",
  sent = 1,
}: {
  asked?: RequestCandidate[];
  suggested?: RequestCandidate[];
  mode?: string;
  entry?: string;
  sent?: number;
} = {}) {
  const counts = requestCounts({
    pending: asked.length,
    asked: asked.length,
    suggested: suggested.length,
    sent,
    needs_you: asked.length,
  });
  const list = vi.spyOn(api, "listRequestsPage").mockImplementation((params) => {
    const items = params.status === "suggested" ? suggested : asked;
    const page: RequestPage = {
      items,
      total: items.length,
      counts,
      people: [],
      languages: [],
      media: { movie: items.length, show: 0 },
    };
    return Promise.resolve(page);
  });
  vi.spyOn(api, "getSettings").mockResolvedValue({ "requests.enabled": true, "requests.watchlist_mode": mode });
  vi.spyOn(api, "getUsers").mockResolvedValue([]);
  vi.spyOn(api, "getArrStatus").mockResolvedValue({ statuses: {}, radarr: "off", sonarr: "off", overseerr: "off" });
  vi.spyOn(api, "getWatchlistStatus").mockResolvedValue({ active: true, read_at: null, feed_checked_at: null, on_schedule_only: [], unread: [] });
  vi.spyOn(api, "listAcquisitionClaims").mockResolvedValue({ items: [], next_offset: null });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[entry]}>
        <RequestsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { lastAsked: () => list.mock.calls.at(-1)?.[0] };
}

const tabs = () => screen.getAllByRole("tab").map((tab) => tab.getAttribute("aria-label") ?? tab.textContent);

describe("Requests page while people can ask on their Watchlists", () => {
  it("opens on what people asked for, and keeps suggestions on their own tab, most wanted first", async () => {
    const asked = { ...TITLE, id: 2, title: "Alien", status: "pending" };
    const { lastAsked } = renderPage({ asked: [asked], suggested: [TITLE] });

    expect(await screen.findByText("Alien")).toBeInTheDocument();
    expect(lastAsked()).toMatchObject({ status: "asked", sort: "recent" });
    expect(tabs()).toEqual(["Asked for (1)", "Suggested (1)", "Sent (1)", "Who asked"]);

    await userEvent.click(screen.getByRole("tab", { name: "Suggested (1)" }));

    expect(await screen.findByText("Heat")).toBeInTheDocument();
    expect(lastAsked()).toMatchObject({ status: "suggested", sort: "demand" });
  });

  it("points to the suggestions when nobody has asked for anything", async () => {
    renderPage({ suggested: [TITLE] });

    expect(await screen.findByText("Nobody is waiting on you")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "See the suggested title" }));

    expect(await screen.findByText("Heat")).toBeInTheDocument();
  });

  it("says who is shown a suggested title, and offers no way to dismiss it", async () => {
    renderPage({ suggested: [TITLE], entry: "/requests?tab=suggested" });

    expect(await screen.findByText("Movie, 8.3, in 4 people’s rows")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("More actions for Heat"));
    expect(screen.getByRole("button", { name: /^Reject: take it out of people’s rows/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Heat" }));

    const actions = screen.getByRole("group", { name: "Actions for the selected titles" });
    expect(within(actions).getByRole("button", { name: "Send 1" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Dismiss/ })).not.toBeInTheDocument();
  });

  it("can dismiss a title a run found, alone or with others ticked", async () => {
    const remove = vi.spyOn(api, "deleteRequests").mockResolvedValue({ deleted: 1 });
    const found = { ...TITLE, id: 2, title: "Alien", status: "pending", in_rows: [] };
    renderPage({ suggested: [TITLE, found], entry: "/requests?tab=suggested" });

    await userEvent.click(await screen.findByLabelText("More actions for Alien"));
    expect(screen.getAllByRole("button", { name: /^Dismiss/ })).toHaveLength(2); // the bar's and this menu's
    await userEvent.click(screen.getByRole("checkbox", { name: "Select Alien" }));
    const actions = screen.getByRole("group", { name: "Actions for the selected titles" });
    await userEvent.click(within(actions).getByRole("button", { name: "Dismiss" }));

    await waitFor(() => expect(remove).toHaveBeenCalledWith([2]));
  });

  it("says when there is nothing to suggest", async () => {
    renderPage({ asked: [{ ...TITLE, status: "pending" }], entry: "/requests?tab=suggested" });
    expect(await screen.findByText("No suggestions")).toBeInTheDocument();
  });

  it("names who a run found a title for beside who is shown it", async () => {
    const found = { ...TITLE, status: "pending", wanters: ["Sarah"], in_rows: [], emailed: ["Mike"] };
    renderPage({ suggested: [found], entry: "/requests?tab=suggested" });

    expect(await screen.findByText("Movie, 8.3, wanted for Sarah, emailed to Mike")).toBeInTheDocument();
  });
});

describe("Requests page while Watchlist requests are off", () => {
  it("lists every waiting title on one tab, also from a link to the suggestions", async () => {
    const waiting = { ...TITLE, status: "pending", wanters: ["Sarah"], in_rows: [] };
    const { lastAsked } = renderPage({ asked: [waiting], mode: "off", entry: "/requests?tab=suggested" });

    expect(await screen.findByText("Heat")).toBeInTheDocument();
    await waitFor(() => expect(lastAsked()).toMatchObject({ status: "pending", sort: "recent" }));
    expect(tabs()).toEqual(["Waiting (1)", "Sent (1)", "Who asked"]);
  });

  it("says nothing is waiting when only suggestions from before are on file", async () => {
    const { lastAsked } = renderPage({ mode: "off", sent: 0, suggested: [TITLE] });
    await waitFor(() => expect(lastAsked()).toMatchObject({ status: "pending" }));
    expect(await screen.findByText("Nothing waiting")).toBeInTheDocument();
  });
});
