import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AdvancedSection } from "@/components/settings/advanced-section";
import type { Settings } from "@/lib/types";

const { putSettings } = vi.hoisted(() => ({
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
}));

vi.mock("@/lib/api", () => ({
  api: { putSettings: (values: Settings) => putSettings(values) },
}));

function renderSection(settings: Settings) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AdvancedSection settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AdvancedSection", () => {
  beforeEach(() => putSettings.mockClear());

  it("marks the saved level active and defaults an unset level to DEBUG", () => {
    renderSection({ "log.level": "TRACE" });
    expect(
      screen
        .getByRole("button", { name: "TRACE" })
        .getAttribute("aria-pressed"),
    ).toBe("true");

    renderSection({});
    // Two DEBUG buttons now on screen (one per render); the second render's is unset → DEBUG active.
    const debug = screen.getAllByRole("button", { name: "DEBUG" });
    expect(debug.some((b) => b.getAttribute("aria-pressed") === "true")).toBe(
      true,
    );
  });

  it("auto-saves the chosen level (no Save button)", async () => {
    renderSection({ "log.level": "INFO" });
    await userEvent.click(screen.getByRole("button", { name: "TRACE" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "log.level": "TRACE" }),
    );
  });

  it("auto-saves run concurrency as a number and defaults to 4", async () => {
    renderSection({});
    expect(
      screen.getByRole("button", { name: "4" }).getAttribute("aria-pressed"),
    ).toBe("true");
    await userEvent.click(screen.getByRole("button", { name: "8" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "run.concurrency": 8 }),
    );
  });

  it("auto-saves the Plex request timeout as a number and defaults to 45s", async () => {
    renderSection({});
    expect(
      screen.getByRole("button", { name: "45s" }).getAttribute("aria-pressed"),
    ).toBe("true");
    await userEvent.click(screen.getByRole("button", { name: "60s" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "plex.timeout_s": 60 }),
    );
  });

  it("opens the custom input when a stored value matches no preset", () => {
    // 120s is not one of the timeout chips — the Custom… input must show it, not silently drop it.
    renderSection({ "plex.timeout_s": 120 });
    const input = screen.getByLabelText(
      /Plex request timeout \(custom value\)/,
    );
    expect((input as HTMLInputElement).value).toBe("120");
  });

  it("defaults both retention knobs to what the server defaults to", async () => {
    renderSection({});

    // Run history: 3 months (settings_store.DEFAULTS). This read `?? 100` — unreachable, and out of
    // the API's 0–24 bound if it ever had been reached.
    const runs = screen.getByRole("group", { name: "History retention" });
    expect(
      within(runs)
        .getByRole("button", { name: "3mo" })
        .getAttribute("aria-pressed"),
    ).toBe("true");

    // The change log: 0, and 0 means for ever — the audit trail outlives the runs around it.
    const events = screen.getByRole("group", { name: "Change log retention" });
    expect(
      within(events)
        .getByRole("button", { name: "Forever" })
        .getAttribute("aria-pressed"),
    ).toBe("true");
  });

  it("auto-saves a change-log limit under its own settings key", async () => {
    renderSection({});
    const events = screen.getByRole("group", { name: "Change log retention" });

    await userEvent.click(within(events).getByRole("button", { name: "6mo" }));

    // The key matters as much as the value: both knobs offer the same chips, and writing this one
    // to `runs.retention` would silently bin run history instead.
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "events.retention": 6 }),
    );
  });

  it("auto-saves a typed custom timeout as a number", async () => {
    renderSection({});
    // Each of the three number knobs has its own Custom… — scope to the timeout group so the click
    // and the input both target the timeout, not concurrency or retention.
    const group = screen.getByRole("group", { name: "Plex request timeout" });
    await userEvent.click(
      within(group).getByRole("button", { name: "Custom…" }),
    );
    const input = within(group).getByLabelText(
      /Plex request timeout \(custom value\)/,
    );
    await userEvent.clear(input);
    await userEvent.type(input, "150");
    expect(putSettings).not.toHaveBeenCalled();
    await userEvent.tab();
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "plex.timeout_s": 150 }),
    );
    // Only the finished number: 1 and 15 were never sent.
    expect(putSettings).toHaveBeenCalledTimes(1);
  });

  it("saves a retyped saved number even while the screen still holds the old one", async () => {
    // Commit 30, then put 24 back before the settings are read again. Skipping "24" because it
    // equals the stale value would leave 30 saved, and a retention box deletes by what is saved.
    renderSection({ "runs.retention": 24 });
    const input = screen.getByLabelText("History retention (custom value)");

    await userEvent.clear(input);
    await userEvent.type(input, "20{Enter}");
    await userEvent.clear(input);
    await userEvent.type(input, "24{Enter}");

    await waitFor(() => expect(putSettings.mock.calls.at(-1)?.[0]).toEqual({ "runs.retention": 24 }));
  });

  it("points the change log at the screen that shows it", () => {
    renderSection({});
    expect(screen.getByRole("link", { name: "Activity → Changes on Plex" })).toHaveAttribute("href", "/activity?tab=changes");
  });

  it("no longer carries 'Disabled people see no rows at all' — it moved to Privacy", () => {
    renderSection({ "privacy.hide_shared_from_disabled": true });
    expect(screen.queryByRole("switch", { name: /disabled people/i })).toBeNull();
  });
});
