import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AskTab } from "@/components/settings/ask-tab";
import type { Settings } from "@/lib/types";

vi.mock("@/components/settings/email-section", () => ({ EmailSection: () => null }));
vi.mock("@/components/settings/trailers-section", () => ({ TrailersSection: () => null }));

function show(settings: Settings) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/settings/ask"]}>
        <AskTab settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const howItWorks = () => screen.getByText("How it works").closest("details")!;

describe("Settings, Requests from people", () => {
  it("opens by saying what people can ask for and how", () => {
    show({ "requests.enabled": true });
    expect(
      screen.getByText(/Everyone on your server can ask for films and shows you don’t have\./),
    ).toHaveTextContent("They ask from their Plex Watchlist, an email or a row in Plex, and you choose what happens next.");
  });

  it("says what to switch on first, and links there", () => {
    show({ "requests.enabled": false, "requests.watchlist_mode": "wait" });
    expect(screen.getByText("Turn on Find missing titles first")).toBeVisible();
    expect(screen.getByRole("link", { name: "Go to Requests" })).toHaveAttribute("href", "/settings/requests#requests");
    expect(howItWorks()).toHaveAttribute("open");
  });

  it.each([
    ["wait", "It waits for you on the Requests page."],
    ["send_all", "Shortlist requests it without asking you"],
  ])("says what happens after someone asks, when Watchlist requests are set to %s", (mode, then) => {
    show({ "requests.enabled": true, "requests.watchlist_mode": mode });
    expect(screen.queryByText("Turn on Find missing titles first")).not.toBeInTheDocument();
    expect(howItWorks()).toHaveTextContent(then);
    expect(howItWorks()).not.toHaveAttribute("open");
  });
});
