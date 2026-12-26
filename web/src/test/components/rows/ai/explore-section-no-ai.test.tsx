import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ExploreSection } from "@/components/rows/ai/explore-section";
import type * as ApiModule from "@/lib/api";
import { blankInput } from "@/lib/rows/collections";
import { fullCollection } from "@/test/support/collection-builders";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getThemeCapabilities: () => Promise.resolve({ ai: false }),
      getThemeRotation: () =>
        Promise.resolve({
          mode: "explore",
          days: 7,
          targets: [{ user_id: 3, name: "Sarah", current: null, next: null, next_due_at: null, history: [] }],
        }),
    },
  };
});

it("says why no other theme can be picked without an AI provider", async () => {
  const saved = fullCollection({ id: 9, theme_mode: "explore" });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ExploreSection input={{ ...blankInput(), theme_mode: "explore" }} collection={saved} onChange={() => {}} onUnfinished={() => {}} />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("Add an AI provider in Settings to write themes.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Pick another" })).toBeDisabled();
});
