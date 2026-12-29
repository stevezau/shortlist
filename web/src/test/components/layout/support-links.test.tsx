/**
 * The sidebar's support block: a star and a coffee, side by side.
 *
 * Two doors because they reach different people. A star is free and needs only a GitHub account; a
 * coffee is a guest checkout, for the Plex owner who has no GitHub account at all — which is most of
 * them, and exactly who a GitHub Sponsors link shut out.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SupportLinks } from "@/components/layout/app-shell";
import { api } from "@/lib/api";

const dismissNotification = vi.spyOn(api, "dismissNotification");

function renderLinks() {
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <SupportLinks />
    </QueryClientProvider>,
  );
  return client;
}

describe("SupportLinks", () => {
  it("links the star to the repo and the coffee to Ko-fi", () => {
    renderLinks();

    const star = screen.getByRole("link", { name: /star on github/i });
    const coffee = screen.getByRole("link", { name: /buy me a coffee/i });

    expect(star.getAttribute("href")).toBe("https://github.com/stevezau/shortlist");
    expect(coffee.getAttribute("href")).toBe("https://ko-fi.com/stevezau");
  });

  it("colours the icons, not the words, so the links are visible without shouting", () => {
    renderLinks();

    const star = screen.getByRole("link", { name: /star on github/i });
    const coffee = screen.getByRole("link", { name: /buy me a coffee/i });

    expect(star.querySelector("svg")?.getAttribute("class")).toContain("fill-primary");
    expect(coffee.querySelector("svg")?.getAttribute("class")).toContain("text-support");
    expect(star.className).toContain("text-muted-foreground");
    expect(coffee.className).toContain("text-muted-foreground");
  });

  it("opens both in a new tab without handing the app's window to the other site", () => {
    renderLinks();

    for (const link of screen.getAllByRole("link")) {
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toContain("noopener");
    }
  });
});

describe("following the star link", () => {
  let client: QueryClient;

  beforeEach(() => {
    dismissNotification.mockReset().mockResolvedValue({ ok: true });
  });

  function star() {
    client = renderLinks();
    const link = screen.getByRole("link", { name: "Star on GitHub" });
    // jsdom would try to navigate.
    link.addEventListener("click", (event) => event.preventDefault());
    return link;
  }

  it.each(["[MouseLeft]", "[MouseMiddle]"])("answers the bell's ask for good on %s", async (button) => {
    await userEvent.pointer({ keys: button, target: star() });

    await waitFor(() => expect(dismissNotification).toHaveBeenCalledExactlyOnceWith("star-on-github"));
  });

  it("says nothing when the answer can't be saved, because GitHub opened anyway", async () => {
    dismissNotification.mockRejectedValue(new Error("offline"));
    const error = vi.spyOn(toast, "error");
    await userEvent.click(star());

    // "error" is set after the hook's onError has run, so a message would be there by now.
    await waitFor(() => expect(client.getMutationCache().getAll()[0]?.state.status).toBe("error"));
    expect(error).not.toHaveBeenCalled();
  });

  it("does not count opening its right-click menu, or buying a coffee", async () => {
    await userEvent.pointer({ keys: "[MouseRight]", target: star() });
    const coffee = screen.getByRole("link", { name: "Buy me a coffee" });
    coffee.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(coffee);

    expect(dismissNotification).not.toHaveBeenCalled();
  });
});
