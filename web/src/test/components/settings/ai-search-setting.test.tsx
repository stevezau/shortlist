import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import { AiSearchSetting } from "@/components/settings/ai-search-setting";
import { resolveSettingsAnchor, searchSettings } from "@/components/settings/sections";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { Settings } from "@/lib/types";

const api = vi.hoisted(() => ({ putSettings: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), api }));

const NAME = "Let your AI help with Library searches";

function renderWith(on: boolean) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AiSearchSetting settings={{ "library.ai_search": on } as Settings} />
    </QueryClientProvider>,
  );
  return screen.getByRole("switch", { name: NAME });
}

beforeEach(() => {
  vi.resetAllMocks();
  api.putSettings.mockResolvedValue({});
});

it.each([true, false])("shows what was answered (%s) and saves the other answer", async (on) => {
  const toggle = renderWith(on);
  expect(toggle).toHaveAttribute("aria-checked", String(on));
  await userEvent.click(toggle);
  expect(api.putSettings).toHaveBeenCalledExactlyOnceWith({ "library.ai_search": !on });
});

it("says why it can't be saved, and goes back", async () => {
  api.putSettings.mockRejectedValue(new ApiError(500, "The database is locked."));
  const toggle = renderWith(false);
  await userEvent.click(toggle);
  expect(await screen.findByText(/The database is locked\./)).toBeInTheDocument();
  expect(toggle).toHaveAttribute("aria-checked", "false");
});

it("is found by the Settings search", () => {
  expect(searchSettings("library search").map((entry) => entry.label)).toContain(NAME);
  expect(resolveSettingsAnchor("library-ai-search")).toEqual({ tab: "connections", anchor: "library-ai-search" });
});
