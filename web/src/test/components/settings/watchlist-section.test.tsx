import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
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
const SCHEDULED = /scheduled read/;

beforeEach(() => {
  putSettings.mockReset().mockResolvedValue({});
  getWatchlistStatus.mockReset().mockResolvedValue(feed(null));
});

describe("Settings, Requests, Watchlist requests", () => {
  it.each([
    ["off", "wait"],
    ["wait", "off"],
    ["send_all", "off"],
  ])("switches from %s to %s", async (before, after) => {
    show({ "requests.watchlist_mode": before });
    const toggle = screen.getByRole("switch", { name: "Watchlist requests" });
    expect(toggle).toHaveAttribute("aria-checked", String(before !== "off"));

    await userEvent.click(toggle);

    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "requests.watchlist_mode": after }));
  });

  it("says nothing while every title is noticed within seconds", async () => {
    getWatchlistStatus.mockResolvedValue(feed(6));
    const client = show(ON);
    await waitFor(() => expect(client.getQueryData([...queryKeys.requests, "watchlists"])).toBeDefined());
    expect(screen.queryByText(SCHEDULED)).not.toBeInTheDocument();
  });

  it.each([
    [["Sam"], "Titles Sam adds are noticed at the next scheduled read."],
    [["Sam", "Alex"], "Titles Sam and Alex add are noticed at the next scheduled read."],
    [
      ["A", "B", "C", "D", "E", "F", "G"],
      "Titles A, B, C and 4 more add are noticed at the next scheduled read.",
    ],
  ])("names who the feeds don't show: %j", async (names, sentence) => {
    getWatchlistStatus.mockResolvedValue(feed(3, names));
    show(ON);
    expect(await screen.findByText(sentence)).toBeInTheDocument();
  });

  it("says how often the lists are read while the feeds are not watched", async () => {
    getWatchlistStatus.mockResolvedValue(feed(null, ["Sam"]));
    show(ON);
    expect(await screen.findByText("New titles are noticed at the next scheduled read.")).toBeInTheDocument();
    expect(screen.queryByText(/Sam/)).not.toBeInTheDocument();
  });

  it.each([
    ["requests from Watchlists are off", {}, "/settings/requests", []],
    ["another tab is showing", ON, "/settings/general", ["idle"]],
    ["this tab is showing", ON, "/settings/requests", ["fetching"]],
  ])("asks only while it shows: %s", (_why, settings, path, asking) => {
    const client = show(settings, path);
    expect(client.getQueryCache().getAll().map((query) => query.state.fetchStatus)).toEqual(asking);
  });
});
