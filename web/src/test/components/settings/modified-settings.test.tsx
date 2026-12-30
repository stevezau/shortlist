import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { DefaultsSection } from "@/components/settings/defaults-section";
import { RecommendationsSection } from "@/components/settings/recommendations-section";
import { queryKeys } from "@/lib/queries";
import type { Settings } from "@/lib/types";

const { putSettings, getSettingDefaults } = vi.hoisted(() => ({
  putSettings: vi.fn((values: Settings) => Promise.resolve(values)),
  getSettingDefaults: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: { putSettings, getSettingDefaults, previewWebPrompt: vi.fn(), testConnection: vi.fn() },
}));

const DEFAULTS: Settings = {
  "candidates.sources": ["tmdb_similar", "tmdb_discover"],
  "recommendations.refresh_days": 8,
  "recommendations.watched_pct": 0,
  "recommendations.recency": 0.5,
  "row.name_template": "✨ {library_name} Picked for You",
  "row.size": 15,
};

function renderWith(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  putSettings.mockClear();
  getSettingDefaults.mockReset().mockResolvedValue(DEFAULTS);
});

it("offers the default, once, only on the settings that differ from it", async () => {
  renderWith(
    <RecommendationsSection
      settings={{ ...DEFAULTS, "recommendations.refresh_days": 30, "recommendations.recency": 0.5 }}
    />,
  );

  const reset = await screen.findByRole("button", { name: "Reset Titles refresh every to 8 days" });
  expect(reset).toHaveTextContent("Reset to 8 days");
  expect(screen.getAllByRole("button", { name: /^Reset .+ to / })).toHaveLength(1);
  expect(screen.queryByText(/modified/i)).not.toBeInTheDocument();
});

it("marks nothing while the defaults are unknown, and nothing when every value is the default", async () => {
  const client = renderWith(<RecommendationsSection settings={DEFAULTS} />);

  await waitFor(() => expect(client.getQueryState([...queryKeys.settings, "defaults"])?.status).toBe("success"));
  expect(screen.queryByRole("button", { name: /^Reset .+ to / })).not.toBeInTheDocument();
});

it("names how much watched is allowed as a plain percentage", async () => {
  renderWith(<RecommendationsSection settings={{ ...DEFAULTS, "recommendations.watched_pct": 0.4 }} />);

  const reset = await screen.findByRole("button", { name: "Reset Already-watched titles to 0%" });
  expect(reset).toHaveTextContent("Reset to 0%");
});

it("resets a modified setting through its own state, so the normal auto-save writes the default", async () => {
  renderWith(<DefaultsSection settings={{ ...DEFAULTS, "row.size": 25 }} />);

  await userEvent.click(await screen.findByRole("button", { name: "Reset How many titles to 15 titles" }));

  await waitFor(() => expect(putSettings).toHaveBeenCalledWith(expect.objectContaining({ "row.size": 15 })));
  expect(screen.queryByRole("button", { name: /^Reset .+ to / })).not.toBeInTheDocument();
});

it.each([
  ["a list", { "candidates.sources": ["tmdb_similar"] }, /^Reset Where picks come from to .+, /],
  ["a long value", { "row.name_template": "Mine" }, /^Reset Row name template to /],
])("shows only Reset on the button when the default is %s", async (_kind, changed, name) => {
  const settings = { ...DEFAULTS, ...changed };
  renderWith(
    <>
      <DefaultsSection settings={settings} />
      <RecommendationsSection settings={settings} />
    </>,
  );

  expect(await screen.findByRole("button", { name })).toHaveTextContent(/^Reset$/);
});

it("leaves keyboard focus on the setting once its button is gone", async () => {
  renderWith(<RecommendationsSection settings={{ ...DEFAULTS, "recommendations.refresh_days": 30 }} />);

  const reset = await screen.findByRole("button", { name: "Reset Titles refresh every to 8 days" });
  const setting = reset.closest("[data-setting]");
  // Focusable before this, a browser would outline the whole setting for an address that names it.
  expect(setting).not.toHaveAttribute("tabindex");
  reset.focus();
  await userEvent.keyboard("{Enter}");

  expect(reset).not.toBeInTheDocument();
  expect(setting).toHaveFocus();
  expect(setting).toHaveTextContent("Titles refresh every");
});

it("saves the language rows are named in", async () => {
  renderWith(<DefaultsSection settings={DEFAULTS} />);

  const picker = screen.getByRole("combobox", { name: "Language for row names" });
  expect(picker).toHaveDisplayValue("English");
  await userEvent.selectOptions(picker, "Dansk");

  // On its own: a language the server refuses must not take the row's name and size down with it.
  await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "row.language": "da" }));
});
