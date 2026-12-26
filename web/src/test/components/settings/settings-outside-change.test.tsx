import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DefaultsSection } from "@/components/settings/defaults-section";
import { useWebhookAlerts } from "@/components/settings/webhook-alerts";
import type * as Api from "@/lib/api";
import type { Settings } from "@/lib/types";

const { putSettings } = vi.hoisted(() => ({
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: { ...actual.api, putSettings, getSettingDefaults: () => Promise.resolve({}) } };
});

function Alerts({ settings }: { settings: Settings }) {
  const alerts = useWebhookAlerts(settings);
  return (
    <button type="button" onClick={() => alerts.toggleEvent("run.failed")}>
      A run failed
    </button>
  );
}

function renderWith(element: (settings: Settings) => React.ReactElement, settings: Settings) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const view = (next: Settings) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>{element(next)}</MemoryRouter>
    </QueryClientProvider>
  );
  const { rerender } = render(view(settings));
  return (next: Settings) => rerender(view(next));
}

describe("a setting changed elsewhere while a settings section is open", () => {
  beforeEach(() => putSettings.mockClear());

  it("is not written back when the owner changes the row size", async () => {
    const change = renderWith((settings) => <DefaultsSection settings={settings} />, {
      "row.name_template": "Old name",
      "row.size": 15,
    });

    change({ "row.name_template": "New name", "row.size": 15 });
    await waitFor(() => expect(screen.getByLabelText(/row name template/i)).toHaveValue("New name"));
    await userEvent.click(screen.getByRole("button", { name: /insert user/i }));

    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings.mock.calls).toEqual([[{ "row.name_template": "New name {user}" }]]);
  });

  it("is kept when the owner ticks another webhook event", async () => {
    const change = renderWith((settings) => <Alerts settings={settings} />, { "notify.webhook.events": [] });

    change({ "notify.webhook.events": ["privacy.exposure"] });
    await userEvent.click(screen.getByRole("button", { name: "A run failed" }));

    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({ "notify.webhook.events": ["run.failed", "privacy.exposure"] }),
    );
  });
});
