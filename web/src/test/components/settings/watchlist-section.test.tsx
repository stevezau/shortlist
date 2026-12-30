import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useWatchlistForm } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistSection } from "@/components/settings/watchlist-section";
import type * as Api from "@/lib/api";
import type { Settings } from "@/lib/types";

const putSettings = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: { putSettings: (values: unknown) => putSettings(values) } };
});

const WEEKLY = "Most titles requested for one person per week";

function Question({ settings }: { settings: Settings }) {
  return <WatchlistSection watchlist={useWatchlistForm(settings)} />;
}

function show(settings: Settings = {}) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Question settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  putSettings.mockReset().mockResolvedValue({});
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
});
