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

  expect(await screen.findByRole("button", { name: "Use default (8 days) for Titles refresh every" })).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: /^Use default/ })).toHaveLength(1);
  expect(screen.queryByText(/modified/i)).not.toBeInTheDocument();
});

it("marks nothing while the defaults are unknown, and nothing when every value is the default", async () => {
  const client = renderWith(<RecommendationsSection settings={DEFAULTS} />);

  await waitFor(() => expect(client.getQueryState([...queryKeys.settings, "defaults"])?.status).toBe("success"));
  expect(screen.queryByRole("button", { name: /^Use default/ })).not.toBeInTheDocument();
});

it("resets a modified setting through its own state, so the normal auto-save writes the default", async () => {
  renderWith(<DefaultsSection settings={{ ...DEFAULTS, "row.size": 25 }} />);

  await userEvent.click(await screen.findByRole("button", { name: "Use default (15 titles) for How many titles" }));

  await waitFor(() => expect(putSettings).toHaveBeenCalledWith(expect.objectContaining({ "row.size": 15 })));
  expect(screen.queryByRole("button", { name: /^Use default/ })).not.toBeInTheDocument();
});

it("saves the language rows are named in", async () => {
  renderWith(<DefaultsSection settings={DEFAULTS} />);

  const picker = screen.getByRole("combobox", { name: "Language for row names" });
  expect(picker).toHaveDisplayValue("English");
  await userEvent.selectOptions(picker, "Dansk");

  // On its own: a language the server refuses must not take the row's name and size down with it.
  await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "row.language": "da" }));
});
