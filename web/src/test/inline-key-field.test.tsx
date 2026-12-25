import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { InlineKeyField } from "@/components/settings/inline-key-field";
import type { Settings } from "@/lib/types";

const { putSettings, testConnection } = vi.hoisted(() => ({
  putSettings: vi.fn((v: Settings) => Promise.resolve(v)),
  testConnection: vi.fn(() => Promise.resolve({ ok: true, message: "works" })),
}));

vi.mock("@/lib/api", () => ({
  apiErrorMessage: (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback),
  api: { putSettings, testConnection },
}));

function renderField(settings: Settings, helpUrl?: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <InlineKeyField
        settingKey="exa.apikey"
        service="exa"
        label="Exa API key"
        settings={settings}
        helpUrl={helpUrl}
      />
    </QueryClientProvider>,
  );
}

describe("InlineKeyField", () => {
  beforeEach(() => {
    putSettings.mockClear();
    testConnection.mockClear();
  });

  it("saves the typed key under its setting key", async () => {
    renderField({});
    fireEvent.change(screen.getByLabelText(/Exa API key/i), {
      target: { value: "exa-secret" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() => expect(putSettings).toHaveBeenCalled());
    expect(putSettings.mock.calls.at(-1)?.[0]).toEqual({
      "exa.apikey": "exa-secret",
    });
  });

  it("says why a save failed, and tries again with what is in the box", async () => {
    putSettings.mockRejectedValueOnce(new Error("That key is too long."));
    renderField({});
    fireEvent.change(screen.getByLabelText(/Exa API key/i), { target: { value: "exa-first" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That key is too long.");

    fireEvent.change(screen.getByLabelText(/Exa API key/i), { target: { value: "exa-second" } });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(putSettings).toHaveBeenCalledTimes(2));
    expect(putSettings.mock.calls.at(-1)?.[0]).toEqual({ "exa.apikey": "exa-second" });
  });

  it("won't save (or wipe) when nothing was typed — Save is disabled", () => {
    renderField({});
    expect(screen.getByRole("button", { name: /save/i })).toBeDisabled();
  });

  it("a saved key shows as the redacted sentinel; Test is enabled, Save is a no-op until retyped", () => {
    renderField({ "exa.apikey": "•••••" });
    expect(screen.getByLabelText(/Exa API key/i)).toHaveValue("•••••");
    expect(screen.getByRole("button", { name: /save/i })).toBeDisabled(); // untouched → no wipe
    expect(screen.getByRole("button", { name: /test/i })).not.toBeDisabled();
  });

  it("Test probes the service's connection and shows what it answered", async () => {
    renderField({ "exa.apikey": "•••••" });
    fireEvent.click(screen.getByRole("button", { name: /test/i }));
    await waitFor(() => expect(testConnection).toHaveBeenCalledWith("exa"));
    expect(await screen.findByText("works")).toBeInTheDocument();
  });

  it("shows a 'Get a key' link to the provider when helpUrl is given", () => {
    renderField({}, "https://dashboard.exa.ai/api-keys");
    const link = screen.getByRole("link", { name: /get a key/i });
    expect(link).toHaveAttribute("href", "https://dashboard.exa.ai/api-keys");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("omits the 'Get a key' link when no helpUrl is provided", () => {
    renderField({});
    expect(
      screen.queryByRole("link", { name: /get a key/i }),
    ).not.toBeInTheDocument();
  });
});
