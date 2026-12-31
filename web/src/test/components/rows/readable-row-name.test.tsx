/** One row, one name: the Rows card and the Runs screens word a seasonal row the same way. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { ReadableRowName } from "@/components/rows/readable-row-name";
import { RowCard } from "@/components/rows/row-card";
import { readableRowName } from "@/components/rows/row-name-parts";
import type * as ApiModule from "@/lib/api";
import type { PlexLibrary } from "@/lib/types";
import { fullCollection } from "@/test/support/collection-builders";

const LIBRARIES: PlexLibrary[] = [{ key: "1", title: "Movies", type: "movie", has_clips: false }];

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => Promise.resolve({}),
    getLibraries: () => Promise.resolve([{ key: "1", title: "Movies", type: "movie" }]),
  },
}));

const SEASONAL = fullCollection({
  name: "{season_emoji} {season} {library_name}",
  seasons: ["halloween"],
  season_status: {
    showing: { slug: "halloween", name: "Halloween", emoji: "🎃", starts: "2026-10-01", ends: "2026-10-31" },
    next: null,
  },
});

describe("a seasonal row's name", () => {
  it("reads the same on the Rows card and on Runs", async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <RowCard collection={SEASONAL} users={[]} onEdit={() => {}} />
          <p data-testid="runs">
            <ReadableRowName row={SEASONAL} libraries={LIBRARIES} />
          </p>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByRole("heading", { name: "🎃 Halloween Movies" })).toBeInTheDocument();
    expect(screen.getByTestId("runs")).toHaveTextContent("🎃 Halloween Movies");
    expect(readableRowName(SEASONAL, LIBRARIES)).toBe("🎃 Halloween Movies");
  });
});
