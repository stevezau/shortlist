import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useWatchlistForm } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistSection } from "@/components/settings/watchlist-section";
import type * as Api from "@/lib/api";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const putSettings = vi.fn();
const getWatchlistStatus = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: { putSettings: (values: unknown) => putSettings(values), getWatchlistStatus: () => getWatchlistStatus() },
  };
});

const WEEKLY = "Most titles requested for one person per week";

function Question({ settings }: { settings: Settings }) {
  return <WatchlistSection watchlist={useWatchlistForm(settings)} />;
}

function show(settings: Settings = {}, path = "/settings/requests") {
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Question settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

/** The status as the server sends it, the feeds having answered `secondsAgo` seconds ago. */
const feed = (secondsAgo: number | null, on_schedule_only: string[] = []) => ({
  active: true,
  read_at: null,
  unread: [],
  feed_checked_at: secondsAgo === null ? null : new Date(Date.now() - secondsAgo * 1000).toISOString(),
  on_schedule_only,
});
const ON: Settings = { "requests.watchlist_mode": "wait" };
const SCHEDULED = /every 30 minutes/;

beforeEach(() => {
  putSettings.mockReset().mockResolvedValue({});
  getWatchlistStatus.mockReset().mockResolvedValue(feed(null));
});

describe("Settings, Requests, Watchlist requests", () => {
  it("does nothing until the owner chooses, and saves the choice and the weekly limit", async () => {
    show();
    expect(screen.getByRole("radio", { name: "Do nothing" })).toBeChecked();

    await userEvent.click(screen.getByRole("radio", { name: "Request everything they add" }));
    const weekly = screen.getByLabelText(WEEKLY);
    await userEvent.clear(weekly);
    await userEvent.type(weekly, "8");
    await userEvent.tab();

    await waitFor(() => {
      const saved = Object.assign({}, ...putSettings.mock.calls.map((call) => call[0]));
      expect(saved).toMatchObject({ "requests.watchlist_mode": "send_all", "requests.watchlist_weekly": 8 });
    });
  });

  it("asks for a weekly limit only when Shortlist requests titles by itself", () => {
    show({ "requests.watchlist_mode": "wait" });
    expect(screen.getByRole("radio", { name: "Ask me first" })).toBeChecked();
    expect(screen.queryByLabelText(WEEKLY)).not.toBeInTheDocument();
  });

  it("says nothing while every title is noticed within seconds", async () => {
    getWatchlistStatus.mockResolvedValue(feed(6));
    const client = show(ON);
    await waitFor(() => expect(client.getQueryData([...queryKeys.requests, "watchlists"])).toBeDefined());
    expect(screen.queryByText(SCHEDULED)).not.toBeInTheDocument();
  });

  it.each([
    [["Sam"], "Titles Sam adds are noticed at the next scheduled read, every 30 minutes by default."],
    [["Sam", "Alex"], "Titles Sam and Alex add are noticed at the next scheduled read, every 30 minutes by default."],
    [
      ["A", "B", "C", "D", "E", "F", "G"],
      "Titles A, B, C and 4 more add are noticed at the next scheduled read, every 30 minutes by default.",
    ],
  ])("names who the feeds don't show: %j", async (names, sentence) => {
    getWatchlistStatus.mockResolvedValue(feed(3, names));
    show(ON);
    expect(await screen.findByText(sentence)).toBeInTheDocument();
  });

  it("says how often the lists are read while the feeds are not watched", async () => {
    getWatchlistStatus.mockResolvedValue(feed(null, ["Sam"]));
    show(ON);
    expect(await screen.findByText("Watchlists are read on a schedule, every 30 minutes by default.")).toBeInTheDocument();
    expect(screen.queryByText(/Sam/)).not.toBeInTheDocument();
  });

  it.each([
    ["requests from Watchlists are off", {}, "/settings/requests"],
    ["another tab is showing", ON, "/settings/general"],
  ])("does not ask while %s", async (_why, settings, path) => {
    const client = show(settings, path);
    // Long enough for a query that was on to have started.
    await act(() => new Promise((done) => setTimeout(done, 20)));
    expect(client.isFetching()).toBe(0);
    expect(getWatchlistStatus).not.toHaveBeenCalled();
  });
});
