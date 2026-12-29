import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import type { LibraryMatch } from "@/lib/types";
import { LibraryPage } from "@/pages/library";

const api = vi.hoisted(() => ({ searchLibraryTitles: vi.fn(), getAlikeTitles: vi.fn(), getLibraryFilters: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  const unanswered = Object.fromEntries(Object.keys(actual.api).map((key) => [key, () => new Promise(() => {})]));
  return { ...actual, api: { ...unanswered, ...api } };
});

const title = (tmdb_id: number, name: string, year: number, media: "movie" | "show" = "movie"): LibraryMatch => ({
  tmdb_id,
  media,
  title: name,
  year,
  genres: [],
  summary: "",
  rating_key: tmdb_id,
  imdb: null,
  rt_critic: null,
  rt_audience: null,
  content_rating: "",
  minutes: null,
});
const MATRIX = title(603, "The Matrix", 1999);
const RELOADED = title(604, "The Matrix Reloaded", 2003);
const RONIN = title(8195, "Ronin", 1998);

function renderAt(at = "/library?tab=similar") {
  const router = createMemoryRouter([{ path: "/library", element: <LibraryPage /> }], { initialEntries: [at] });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

async function findSimilar(name: string) {
  await userEvent.type(screen.getByRole("searchbox", { name: "A title you own" }), name);
  await userEvent.click(screen.getByRole("button", { name: "Find similar" }));
}

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  api.searchLibraryTitles.mockResolvedValue({ named: [MATRIX, RELOADED], close: [], found: [RONIN], how: "words" });
  api.getAlikeTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "alike" });
  api.getLibraryFilters.mockReturnValue(new Promise(() => {}));
});

describe("Similar titles on the Library page", () => {
  it("goes straight to the title called exactly that", async () => {
    renderAt();
    await findSimilar("matrix");

    expect(await screen.findByRole("heading", { name: "Closest to The Matrix (1999)" })).toBeInTheDocument();
    expect(await screen.findByText("Ronin (1998)")).toBeInTheDocument();
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 603, null, {});
    expect(screen.getByText("1 title closest to The Matrix (1999)")).toHaveAttribute("role", "status");
  });

  it("asks for shows only, and says to widen it when there are none", async () => {
    api.getAlikeTitles.mockResolvedValue({ named: [], close: [], found: [], how: "alike" });
    renderAt("/library?tab=similar&title=The+Matrix&to=movie-603&as=The+Matrix+(1999)&media=show");

    expect(await screen.findByText("Try films and shows together.")).toBeInTheDocument();
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 603, "show", {});
  });

  it("takes the name as typed before one that only adds a The", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [title(1, "The Heat", 2013), title(2, "Heat", 1995)], close: [], found: [], how: "words" });
    renderAt();
    await findSimilar("heat");

    expect(await screen.findByRole("heading", { name: "Closest to Heat (1995)" })).toBeInTheDocument();
  });

  it("asks which one when the name fits several, then moves to its list", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [title(1, "Dune", 1984), title(2, "Dune", 2021)], close: [], found: [], how: "words" });
    renderAt();
    await findSimilar("Dune");
    expect(api.getAlikeTitles).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("button", { name: /Dune \(2021\)/ }));

    const heading = await screen.findByRole("heading", { name: "Closest to Dune (2021)" });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(api.getAlikeTitles).toHaveBeenCalledWith("movie", 2, null, {});
  });

  it("offers a misspelled title's closest spelling", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [MATRIX], found: [], how: "words" });
    renderAt();
    await findSimilar("The Matrx");

    expect(await screen.findByRole("heading", { name: "Closest to The Matrix (1999)" })).toBeInTheDocument();
  });

  it("says when no title has that name", async () => {
    api.searchLibraryTitles.mockResolvedValue({ named: [], close: [], found: [RONIN], how: "description" });
    renderAt();
    await findSimilar("Oppenheimer");

    expect(await screen.findByText("You have no title called “Oppenheimer”.")).toBeInTheDocument();
    expect(screen.queryByText("Ronin (1998)")).not.toBeInTheDocument();
  });

  it("goes on to the titles like one of the answers, and a new name starts again", async () => {
    const router = renderAt("/library?tab=similar&title=Matrix&to=movie-603&as=The+Matrix+%281999%29");
    await userEvent.click(await screen.findByRole("button", { name: "More like this" }));

    expect(await screen.findByRole("heading", { name: "Closest to Ronin (1998)" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveValue("Ronin");

    await userEvent.clear(screen.getByRole("searchbox"));
    await findSimilar("The Matrix");
    expect(await screen.findByRole("heading", { name: "Closest to The Matrix (1999)" })).toBeInTheDocument();
    expect(router.state.location.search).not.toContain("to=");
  });
});

describe("What is this page?", () => {
  it("goes when it was read, and stays gone", async () => {
    renderAt("/library");
    await userEvent.click(screen.getByRole("button", { name: "Got it" }));

    expect(screen.queryByRole("heading", { name: "What is this page?" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Search" })).toHaveFocus();

    renderAt("/library");
    expect(screen.queryByRole("heading", { name: "What is this page?" })).not.toBeInTheDocument();
  });
});
