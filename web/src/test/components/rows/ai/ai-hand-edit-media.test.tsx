import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AiHandEdit } from "@/components/rows/ai/ai-hand-edit";
import type * as ApiModule from "@/lib/api";
import type { CollectionInput, Theme } from "@/lib/types";

const { getTmdbTags } = vi.hoisted(() => ({ getTmdbTags: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { ...actual.api, getTmdbTags } };
});

function renderEditor(media: CollectionInput["media"], saved: Partial<Theme> | null = null, onPending = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <AiHandEdit
          input={{ media } as CollectionInput}
          saved={saved && ({ tags: [], genres: [], collections: [], picks: [], rules: {}, ...saved } as Theme)}
          pending={null}
          onPending={onPending}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("a hand-written list on a TV row", () => {
  it("offers no genres, which only ever add films, and talks about shows", () => {
    renderEditor("show");

    expect(screen.queryByLabelText("Add a genre")).toBeNull();
    expect(screen.getByText("Add a tag or title.")).toBeInTheDocument();
    expect(screen.getByText("No shows picked yet.")).toBeInTheDocument();
  });

  it("lets genres it already holds be removed, and does not count them", () => {
    renderEditor("show", { genres: ["horror"] });

    expect(screen.getByRole("button", { name: "Remove genre horror" })).toBeInTheDocument();
    expect(screen.getByText("Genres add films only, so they add nothing to this row.")).toBeInTheDocument();
    expect(screen.getByText("Add a tag or title.")).toBeInTheDocument();
  });

  it("saves an edited list as covering shows, whatever it covered before", async () => {
    const onPending = vi.fn();
    renderEditor("show", { name: "Heists", media: ["movie", "show"], genres: ["horror"] }, onPending);

    await userEvent.click(screen.getByRole("button", { name: "Remove genre horror" }));

    expect(onPending).toHaveBeenCalledWith(
      expect.objectContaining({ draft: expect.objectContaining({ media: ["show"] }) }),
    );
  });

  it("counts each tag's shows", async () => {
    getTmdbTags.mockResolvedValue([{ id: 5, name: "heist", movies: 900, shows: 12 }]);
    renderEditor("show");

    await userEvent.type(screen.getByRole("searchbox", { name: "Search TMDB tags" }), "heist");

    expect(await screen.findByText("(12 shows on TMDB)")).toBeInTheDocument();
    expect(getTmdbTags).toHaveBeenCalledWith("heist", "show");
  });
});

describe("a hand-written list on a film row", () => {
  it("says what a genre adds", () => {
    renderEditor("movie");

    expect(screen.getByLabelText("Add a genre")).toBeInTheDocument();
    expect(screen.getByText("Adds that genre's well-rated films.")).toBeInTheDocument();
  });
});
