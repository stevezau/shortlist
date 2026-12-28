import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { RowPicks } from "@/components/runs/row-picks";
import type { RunLibraryBreakdown } from "@/lib/types";
import { makeEntry, makePick } from "@/test/support/run-fixtures";

const show = (patch: Partial<RunLibraryBreakdown>) => render(<RowPicks entry={makeEntry(patch)} />);

const matrix = makePick({
  title: "The Matrix",
  year: 1999,
  rating: 8.2,
  tmdb_id: 603,
  media_type: "movie",
  sources: ["tmdb_similar"],
  affinity: 1,
});

const lines = () => screen.getAllByRole("listitem").map((item) => item.textContent ?? "");

describe("RowPicks — one title", () => {
  it("shows the year, and names the only score source once", () => {
    show({ picks: [matrix] });

    expect(lines()[0]).toContain("The Matrix (1999)");
    expect(lines()[0]).toContain("8.2");
    expect(screen.getByText("TMDB score")).toBeInTheDocument();
    // Still read out beside the number, just not drawn twice.
    expect(screen.getByText("TMDB", { selector: "span.sr-only" })).toBeInTheDocument();
  });

  it("names each score's source when they differ, preferring the one the row sorted on", () => {
    show({
      picks: [
        matrix,
        makePick({ rank: 2, title: "Heat", rating: 7.4, order_rating: 7.7, order_rating_source: "imdb" }),
        makePick({ rank: 3, title: "Ronin", rating: 7.4, order_rating: 0, order_rating_source: "imdb" }),
      ],
    });

    expect(lines()[0]).toContain("TMDB 8.2");
    expect(lines()[1]).toContain("IMDb 7.7");
    expect(lines()[1]).not.toContain("7.4");
    expect(lines()[2]).toContain("IMDb Unrated");
    expect(screen.queryByText(/ score$/)).not.toBeInTheDocument();
    expect(document.querySelector(".sr-only")).toBeNull();
  });

  it("shows no year and no score of zero for a title with neither", () => {
    show({ picks: [makePick({ title: "Heat", year: null, rating: 0 })] });

    // Rank, title and nothing else.
    expect(lines()).toEqual(["1Heat"]);
    expect(screen.queryByText(/ score$/)).not.toBeInTheDocument();
  });

  it("opens where it came from and the three places to look it up", async () => {
    show({ picks: [matrix] });
    expect(screen.queryByRole("link")).not.toBeInTheDocument();

    const title = screen.getByRole("button", { name: /The Matrix/ });
    await userEvent.click(title);

    expect(title).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Suggested by Similar titles (TMDB), close match")).toBeInTheDocument();
    expect(screen.getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["TMDB", "https://www.themoviedb.org/movie/603"],
      ["IMDb", "https://www.imdb.com/find/?q=The%20Matrix&s=tt"],
      ["Trakt", "https://trakt.tv/search/tmdb/603?id_type=movie"],
    ]);
    for (const link of screen.getAllByRole("link")) {
      expect(link).toHaveAttribute("target", "_blank");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
    }
  });

  it("uses TMDB's tv path for a show", async () => {
    show({ picks: [{ ...matrix, media_type: "show" }] });
    await userEvent.click(screen.getByRole("button", { name: /The Matrix/ }));

    expect(screen.getByRole("link", { name: "TMDB" })).toHaveAttribute("href", "https://www.themoviedb.org/tv/603");
  });

  it("is not a button when there is nothing to open", () => {
    show({ picks: [makePick({ title: "Heat" })] });

    expect(screen.getByText("Heat")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("RowPicks — what the run changed", () => {
  const remake = [
    makePick({ rank: 1, title: "Solaris", year: 1972, rating_key: 11 }),
    makePick({ rank: 2, title: "Solaris", year: 2002, rating_key: 22 }),
    makePick({ rank: 3, title: "Heat", rating_key: 33 }),
  ];
  const marked = () => lines().map((text) => text.includes("New"));

  it("marks only the added one of two titles with the same name", () => {
    show({ picks: remake, added: ["Solaris"], added_keys: [22] });

    expect(marked()).toEqual([false, true, false]);
    expect(screen.getByText("3 titles, 1 new")).toBeInTheDocument();
  });

  it("goes by title on a run recorded without rating keys", () => {
    show({ picks: remake, added: ["Solaris"] });

    expect(marked()).toEqual([true, true, false]);
  });

  it("says all new in the caption, with no mark on each", () => {
    show({ picks: remake, added: ["Solaris", "Heat"] });

    expect(screen.getByText("3 titles, all new")).toBeInTheDocument();
    expect(marked()).toEqual([false, false, false]);
  });

  it("says a row is new, and why one was deleted", () => {
    show({ picks: [matrix], created: true, deleted: ["Old Favourites"] });

    expect(screen.getByText("1 title, new row")).toBeInTheDocument();
    expect(screen.getByText(/Row deleted/)).toHaveTextContent("Old Favourites");
  });

  it("speaks of several deleted rows in the plural", () => {
    show({ deleted: ["Old Favourites", "Rewatch"] });

    expect(screen.getByText(/Rows deleted.*no longer gets them/)).toHaveTextContent("Old Favourites, Rewatch");
  });

  it("keeps removed titles behind a count", async () => {
    show({ picks: [], removed: ["Ronin", "Heat"] });
    expect(screen.getByText("No titles in this library.")).toBeInTheDocument();
    expect(screen.getByText("Ronin, Heat")).not.toBeVisible();

    await userEvent.click(screen.getByText("2 titles removed"));

    expect(screen.getByText("Ronin, Heat")).toBeVisible();
  });
});

describe("RowPicks — a long row", () => {
  const picks = Array.from({ length: 12 }, (_, i) => makePick({ rank: 12 - i, title: `Title ${12 - i}` }));

  it("shows the ten best ranked, then all of them on request", async () => {
    show({ picks });
    expect(lines()).toEqual(Array.from({ length: 10 }, (_, i) => `${i + 1}Title ${i + 1}`));

    await userEvent.click(screen.getByRole("button", { name: "Show all 12" }));
    expect(lines()).toHaveLength(12);
    await userEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(lines()).toHaveLength(10);
  });
});
