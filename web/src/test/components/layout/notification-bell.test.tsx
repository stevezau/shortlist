import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { NotificationBell } from "@/components/layout/notification-bell";
import type * as ApiModule from "@/lib/api";
import type { AppNotification } from "@/lib/types";

const { getNotifications, dismissNotification } = vi.hoisted(() => ({
  getNotifications: vi.fn<typeof ApiModule.api.getNotifications>(),
  dismissNotification: vi.fn<typeof ApiModule.api.dismissNotification>(() => Promise.resolve({ ok: true })),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getNotifications: () => getNotifications(),
    dismissNotification: (id: string) => dismissNotification(id),
  },
}));

function renderBell() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <NotificationBell />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const UPDATE: AppNotification = {
  id: "update-9.9.9",
  severity: "info",
  title: "Shortlist 9.9.9 is available",
  body: "A newer version has been released.",
  action_url: "https://github.com/stevezau/shortlist/releases/tag/v9.9.9",
  action_label: "View release",
  dismissable: true,
  call_to_action: false,
};

const FAILED: AppNotification = {
  id: "run-failed-3",
  severity: "error",
  title: "The last run failed",
  body: "The most recent run ended in an error.",
  action_url: "/runs/3",
  action_label: "See the run",
  dismissable: true,
  call_to_action: false,
};

const STAR: AppNotification = {
  id: "star-on-github",
  severity: "info",
  title: "Like Shortlist?",
  body: "We'd appreciate a star on GitHub, as it helps other Plex owners find Shortlist. You won't see this again.",
  action_url: "https://github.com/stevezau/shortlist",
  action_label: "Star on GitHub",
  dismissable: true,
  call_to_action: true,
};

describe("NotificationBell", () => {
  beforeEach(() => {
    getNotifications.mockReset();
    dismissNotification.mockClear();
  });

  it("badges the count and lists the notifications when opened", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [FAILED, UPDATE] });
    renderBell();
    // The badge shows the count once loaded.
    const bell = await screen.findByRole("button", {
      name: /Notifications \(2\)/,
    });
    await userEvent.click(bell);
    expect(screen.getByText("The last run failed")).toBeTruthy();
    expect(screen.getByText("Shortlist 9.9.9 is available")).toBeTruthy();
    // The error's action is an internal link; the update's is an external release link.
    expect(screen.getByRole("link", { name: "See the run" })).toHaveAttribute(
      "href",
      "/runs/3",
    );
    expect(screen.getByRole("link", { name: "View release" })).toHaveAttribute(
      "target",
      "_blank",
    );
  });

  it("shows an all-caught-up empty state and no badge when there's nothing", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [] });
    renderBell();
    const bell = await screen.findByRole("button", { name: "Notifications" });
    expect(bell.textContent).not.toMatch(/\d/); // no count badge
    await userEvent.click(bell);
    expect(screen.getByText(/^No notifications\.$/)).toBeTruthy();
  });

  it("dismisses a notification by its id", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [UPDATE] });
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", { name: /Notifications/ }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() =>
      expect(dismissNotification).toHaveBeenCalledWith("update-9.9.9"),
    );
  });

  it("says so when a dismissal fails", async () => {
    dismissNotification.mockRejectedValueOnce(new Error("offline"));
    const failed = vi.spyOn(toast, "error");
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [UPDATE] });
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", { name: /Notifications/ }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(failed).toHaveBeenCalledWith("Couldn’t dismiss that notification. Try again."));
  });

  it("keeps the paragraph break in a multi-paragraph body", async () => {
    // The server writes some bodies as two paragraphs separated by a blank line — the shelf
    // contention one carries the "which Agregarr are you running" advice that way. HTML collapses
    // that to a single space by default, which turns the longest notification we send into a wall
    // of text, so the renderer has to honour the break.
    getNotifications.mockResolvedValue({
      dismissed: [],
      notifications: [
        { ...UPDATE, body: "First paragraph.\n\nSecond paragraph." },
      ],
    });
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", { name: /Notifications/ }),
    );

    const body = screen.getByText(/First paragraph/);
    expect(body).toHaveClass("whitespace-pre-line");
    // The newlines must survive into the DOM, not just be styled — a body the server sent with a
    // break and the UI stored without one would render identically to a collapsed single paragraph.
    expect(body.textContent).toBe("First paragraph.\n\nSecond paragraph.");
  });
});

describe("NotificationBell call to action", () => {
  beforeEach(() => {
    getNotifications.mockReset();
    dismissNotification.mockClear();
  });

  it("renders the action as a button-styled link that opens in a new tab and dismisses on click", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [STAR] });
    renderBell();
    await userEvent.click(await screen.findByRole("button", { name: /Notifications/ }));

    const star = screen.getByRole("link", { name: "Star on GitHub" });
    expect(star.getAttribute("href")).toBe("https://github.com/stevezau/shortlist");
    expect(star.getAttribute("target")).toBe("_blank");
    expect(star.getAttribute("rel")).toContain("noopener");
    expect(star.className).toContain("bg-primary");

    // Stop the browser following the link, jsdom would try to navigate.
    star.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(star);
    await waitFor(() => expect(dismissNotification).toHaveBeenCalledWith("star-on-github"));
  });

  it("dismisses on a middle click, which opens the link without a click event, and not on a right click", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [STAR] });
    renderBell();
    await userEvent.click(await screen.findByRole("button", { name: /Notifications/ }));
    const star = screen.getByRole("link", { name: "Star on GitHub" });

    await userEvent.pointer({ keys: "[MouseRight]", target: star });
    expect(dismissNotification).not.toHaveBeenCalled();

    await userEvent.pointer({ keys: "[MouseMiddle]", target: star });
    await waitFor(() => expect(dismissNotification).toHaveBeenCalledWith("star-on-github"));
  });

  it("leaves an ordinary action as a text link that does not dismiss", async () => {
    getNotifications.mockResolvedValue({ dismissed: [], notifications: [FAILED, UPDATE] });
    renderBell();
    await userEvent.click(await screen.findByRole("button", { name: /Notifications/ }));

    const update = screen.getByRole("link", { name: "View release" });
    expect(update.className).not.toContain("bg-primary");
    update.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(update);
    await userEvent.click(screen.getByRole("link", { name: "See the run" }));
    expect(dismissNotification).not.toHaveBeenCalled();
  });
});

describe("NotificationBell when the fetch fails", () => {
  it("does not report an error as 'No notifications'", async () => {
    // `data?.notifications ?? []` made a failed fetch and a genuinely quiet server identical, so an
    // unreachable API rendered the most reassuring sentence in the app. This is the bell that
    // surfaces privacy problems and failed runs — silence has to mean silence.
    getNotifications.mockRejectedValue(new Error("network"));
    renderBell();

    await userEvent.click(
      await screen.findByRole("button", { name: /notifications/i }),
    );

    expect(
      await screen.findByText(/couldn.t load notifications/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^No notifications\.$/)).not.toBeInTheDocument();
  });

  it("offers a retry when it fails", async () => {
    getNotifications.mockRejectedValue(new Error("network"));
    renderBell();

    await userEvent.click(
      await screen.findByRole("button", { name: /notifications/i }),
    );

    expect(
      await screen.findByRole("button", { name: /try again/i }),
    ).toBeInTheDocument();
  });
});
