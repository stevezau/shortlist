import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RecommendationsSection } from "@/components/settings/recommendations-section";
import type * as Api from "@/lib/api";
import type { Settings } from "@/lib/types";

const { getLibraryStatus, putSettings } = vi.hoisted(() => ({ getLibraryStatus: vi.fn(), putSettings: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: { getLibraryStatus, putSettings, previewWebPrompt: vi.fn(), getSettingDefaults: () => new Promise(() => {}) },
  };
});

function show(settings: Settings = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/defaults"]}>
        <Routes>
          <Route path="/settings/:tab" element={<RecommendationsSection settings={settings} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { client };
}

const status = (values: object = {}) => ({ enabled: true, titles: 15072, ready: 9100, problem: null, ...values });
const source = () => screen.getByRole("switch", { name: "Enable Similar titles in your library" });

beforeEach(() => {
  getLibraryStatus.mockReset().mockResolvedValue(status());
  putSettings.mockReset().mockResolvedValue({});
});

describe("Where picks come from: Similar titles in your library", () => {
  it("is on by default and says how far the reading has got", async () => {
    show();
    expect(source()).toBeChecked();
    expect(await screen.findByText("Reading your library: 9,100 of 15,072 titles done.")).toBeVisible();
  });

  it("shows a problem as the server wrote it", async () => {
    getLibraryStatus.mockResolvedValue(status({ problem: "The model files are missing." }));
    show();
    expect(await screen.findByText("The model files are missing.")).toBeVisible();
    expect(screen.queryByText(/Reading your library/)).not.toBeInTheDocument();
  });

  it("says nothing once every title is read", async () => {
    const { client } = show();
    await screen.findByText(/Reading your library/);
    getLibraryStatus.mockResolvedValue(status({ ready: 15072 }));
    await client.refetchQueries({ queryKey: ["library", "status"] });
    await waitFor(() => expect(screen.queryByText(/Reading your library/)).not.toBeInTheDocument());
  });

  it("saves the switch, and locks the source with a reason while it is off", async () => {
    show();
    await userEvent.click(screen.getByRole("switch", { name: "Compare titles by what they are about" }));
    expect(source()).toBeDisabled();
    expect(screen.getByText("Turn on Compare titles by what they are about first.")).toBeVisible();
    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "library.similarity": false }));
  });
});
