import userEvent from "@testing-library/user-event";
import { screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MovieNightCard } from "@/components/rows/movie-night-card";
import type * as ApiModule from "@/lib/api";
import { fullCollection } from "@/test/support/collection-builders";
import { renderWithProviders } from "@/test/support/render-app";

const { setMovieNightEnd, deleteCollection } = vi.hoisted(() => ({
  setMovieNightEnd: vi.fn(),
  deleteCollection: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      setMovieNightEnd: (id: number, body: unknown) => setMovieNightEnd(id, body),
      deleteCollection: (id: number) => deleteCollection(id),
    },
  };
});

const night = fullCollection({ id: 9, name: "Movie night", movie_night: true, ends_at: "2026-12-28T06:00:00Z" });

describe("MovieNightCard", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    setMovieNightEnd.mockResolvedValue({ collection_id: 9, ends_at: "2027-01-04T06:00:00Z" });
    deleteCollection.mockResolvedValue(undefined);
  });

  it("changes when the movie night ends", async () => {
    renderWithProviders(<MovieNightCard collection={night} />);
    await userEvent.click(screen.getByRole("button", { name: "Next Sunday" }));
    await userEvent.click(screen.getByRole("button", { name: "Change when it ends" }));

    await waitFor(() => expect(setMovieNightEnd).toHaveBeenCalledWith(9, { ends: "next_sunday", date: null }));
  });

  it("ends it only after a second click", async () => {
    renderWithProviders(<MovieNightCard collection={night} />);
    await userEvent.click(screen.getByRole("button", { name: "End it now" }));
    expect(deleteCollection).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Remove it from Plex" }));

    await waitFor(() => expect(deleteCollection).toHaveBeenCalledWith(9));
  });

  it("lists the films it is fixed to", () => {
    renderWithProviders(<MovieNightCard collection={{ ...night, night_films: [{ title: "Game Night", year: 2018 }] }} />);

    expect(screen.getByRole("list", { name: "Films" })).toHaveTextContent("Game Night (2018)");
  });
});
