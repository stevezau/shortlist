import { describe, expect, it } from "vitest";

import { describeSearch, readQuery } from "@/lib/library-query";

const OPTIONS = {
  genres: ["Comedy", "Crime", "Documentary", "Drama", "Family", "Horror", "Science Fiction", "Sci-Fi & Fantasy"],
  age_ratings: ["15", "M", "PG-13", "R"],
  countries: ["France", "Republic of Korea", "United Kingdom"],
};

describe("readQuery", () => {
  it.each<[string, string, Record<string, string>]>([
    ["sci-fi with rating above 7", "", { genre: "Science Fiction", rating: "7" }],
    [
      "slow drama about losing someone rated above 7",
      "slow drama about losing someone",
      { rating: "7" },
    ],
    ["IMDb score of at least 7.7", "", { rating: "7.5" }],
    ["show me good films 9+", "", { rating: "8.5", media: "movie" }],
    ["heist 7 or higher", "heist", { rating: "7" }],
    ["thrilling heists above 8 on imdb", "thrilling heists", { rating: "8" }],
    ["scifi after 2010", "", { genre: "Science Fiction", from: "2011" }],
    ["films since 2010", "", { from: "2010", media: "movie" }],
    ["comedies before 1990", "", { genre: "Comedy", to: "1989" }],
    ["crime between 1990 and 1999", "", { genre: "Crime", from: "1990", to: "1999" }],
    ["from 1990 to 1999", "", { from: "1990", to: "1999" }],
    ["a sci-fi film rated above 7", "", { genre: "Science Fiction", rating: "7", media: "movie" }],
    ["horror movie from the 1990s", "", { genre: "Horror", from: "1990", to: "1999", media: "movie" }],
    ["80s films", "", { from: "1980", to: "1989", media: "movie" }],
    ["horror from the 1990s", "", { genre: "Horror", from: "1990", to: "1999" }],
    ["kids docs", "kids docs", {}],
    ["kids movies", "", { genre: "Family", media: "movie" }],
    ["PG-13 french films", "", { age: "PG-13", country: "France", media: "movie" }],
    ["rated R films from France", "", { age: "R", country: "France", media: "movie" }],
    ["korean dramas rated above 8", "", { genre: "Drama", country: "Republic of Korea", rating: "8" }],
    ["horror from South Korea", "", { genre: "Horror", country: "Republic of Korea" }],
    ["japanese horror", "japanese horror", {}],
    ["The French Dispatch", "The French Dispatch", {}],
    ["from France with love", "from France with love", {}],
    ["rated R films in France", "", { age: "R", country: "France", media: "movie" }],
    ["slow horror comedy", "slow horror comedy", {}],
    ["horror comedy rated above 6", "horror comedy", { rating: "6" }],
    ["romcom", "romcom", {}],
    ["2012", "2012", {}],
    ["1917", "1917", {}],
    ["M", "M", {}],
    ["Before Sunrise", "Before Sunrise", {}],
    ["After Hours", "After Hours", {}],
    ["9 to 5", "9 to 5", {}],
    ["Seven", "Seven", {}],
    ["Se7en", "Se7en", {}],
    ["30 Rock", "30 Rock", {}],
    ["The 100", "The 100", {}],
    ["7+ Up", "7+ Up", {}],
    ["drama set in the 90s", "drama set in the 90s", {}],
    ["rated above 4", "rated above 4", {}],
    ["80s and 90s", "80s and 90s", {}],
    ["women in their 30s", "women in their 30s", {}],
    ["a man in his 40s", "a man in his 40s", {}],
    ["her life in her 20s", "her life in her 20s", {}],
    ["films from 1999", "", { from: "1999", to: "1999", media: "movie" }],
    ["horror in 1999", "", { genre: "Horror", from: "1999", to: "1999" }],
    ["from 2010 onwards", "", { from: "2010" }],
    ["from 2010 on", "", { from: "2010" }],
    ["since 2010", "", { from: "2010" }],
    ["since 2010 onwards", "", { from: "2010" }],
    ["from 2010 or later", "", { from: "2010" }],
    ["1990s or later", "", { from: "1990" }],
    ["1990s or earlier", "", { to: "1999" }],
    ["not from the 90s", "not from the 90s", {}],
    ["not rated above 7", "not rated above 7", {}],
    ["not horror", "not horror", {}],
    ["no horror", "no horror", {}],
    ["comedy shows", "", { genre: "Comedy", media: "show" }],
    ["crime series", "", { genre: "Crime", media: "show" }],
    ["good tv", "good tv", {}],
    ["heist films rated above 7", "heist films", { rating: "7", media: "movie" }],
    ["shows about chefs", "shows about chefs", {}],
    ["show me heists", "show me heists", {}],
    ["comedy films and shows", "", { genre: "Comedy" }],
    ["films and shows", "films and shows", {}],
    ["movies above 7 rating", "", { rating: "7", media: "movie" }],
    ["films above rating 7 in the last year", "", { rating: "7", from: "2025", media: "movie" }],
    ["shows with a rating of 8/10 or higher", "", { rating: "8", media: "show" }],
    ["rating of 8 or lower", "rating of 8 or lower", {}],
    ["over a 7.5 imdb score", "", { rating: "7.5" }],
    ["higher than 8 rating on imdb", "", { rating: "8" }],
    ["movies 7+ rating", "", { rating: "7", media: "movie" }],
    ["comedies 7 or better", "", { genre: "Comedy", rating: "7" }],
    ["kids 7 or above", "kids 7 or above", {}],
    ["find new films to watch within 2024-2026", "", { from: "2024", to: "2026", media: "movie" }],
    ["heists within 2024 to 2026", "heists", { from: "2024", to: "2026" }],
    ["comedies 1990-1999", "", { genre: "Comedy", from: "1990", to: "1999" }],
    ["the great war 1914-1918", "the great war 1914-1918", {}],
    ["the great war 1914-1918 under 90 minutes", "the great war 1914-1918", { length: "90" }],
    ["2026-2024", "2026-2024", {}],
    ["2024-2026 rated above 7", "", { rating: "7", from: "2024", to: "2026" }],
    ["heists 2024-2026 rated above 7", "heists 2024-2026", { rating: "7" }],
    ["comedies within 2024 to 2026, 7 or better", "", { genre: "Comedy", rating: "7", from: "2024", to: "2026" }],
    ["films over the last 3 years", "", { from: "2023", media: "movie" }],
    ["horror released in 2024", "", { genre: "Horror", from: "2024", to: "2024" }],
    ["films released before 1990", "", { to: "1989", media: "movie" }],
    ["heists from the past 5 years", "heists", { from: "2021" }],
    ["films from last year", "", { from: "2025", to: "2025", media: "movie" }],
    ["shows released this year", "", { from: "2026", to: "2026", media: "show" }],
    ["in the last year of his life", "in the last year of his life", {}],
    ["This Year's Love", "This Year's Love", {}],
    ["something new", "something new", {}],
    ["films under 90 minutes", "", { length: "90", media: "movie" }],
    ["comedies under 90 min", "", { genre: "Comedy", length: "90" }],
    ["heists shorter than 100 minutes", "heists", { length: "100" }],
    ["films less than 2 hours long", "", { length: "120", media: "movie" }],
    ["horror that is under two hours", "", { genre: "Horror", length: "120" }],
    ["films no longer than an hour and a half", "", { length: "90", media: "movie" }],
    ["films up to two and a half hours", "", { length: "150", media: "movie" }],
    ["films at most 1.5 hours", "", { length: "90", media: "movie" }],
    ["films under 1h30", "", { length: "90", media: "movie" }],
    ["films under 1 hour 45 minutes", "", { length: "105", media: "movie" }],
    ["shows under half an hour", "", { length: "30", media: "show" }],
    ["shows under 30 minutes an episode", "", { length: "30", media: "show" }],
    ["films 90 minutes or less", "", { length: "90", media: "movie" }],
    ["90 minutes or less, comedies", "", { genre: "Comedy", length: "90" }],
    ["films 90 min max", "", { length: "90", media: "movie" }],
    [
      "sci-fi films under 2 hours rated above 7 from the 90s",
      "",
      { genre: "Science Fiction", length: "120", rating: "7", from: "1990", to: "1999", media: "movie" },
    ],
    ["7+ comedies under 90 minutes", "", { genre: "Comedy", rating: "7", length: "90" }],
    ["comedies 1990-1999 under 90 minutes", "", { genre: "Comedy", from: "1990", to: "1999", length: "90" }],
    ["90 minutes or less", "", { length: "90" }],
    ["90 minutes or less from the 90s", "", { length: "90", from: "1990", to: "1999" }],
    ["90 minutes or less rated above 7", "", { length: "90", rating: "7" }],
    ["comedies under 2 hours or less", "", { genre: "Comedy", length: "120" }],
    ["films up to 90 minutes max", "", { length: "90", media: "movie" }],
    ["films with a running time of less than 100 minutes", "", { length: "100", media: "movie" }],
    ["films that run under 90 minutes", "", { length: "90", media: "movie" }],
    ["films not over 2 hours", "", { length: "120", media: "movie" }],
    ["comedies, nothing longer than 90 minutes", "", { genre: "Comedy", length: "90" }],
    ["heists under 90 minutes to watch", "heists to watch", { length: "90" }],
    ["shows 30 minutes or less", "", { length: "30", media: "show" }],
    ["comedies 30 minutes or less", "", { genre: "Comedy", length: "30" }],
    ["30 Minutes or Less", "30 Minutes or Less", {}],
    ["the film 30 minutes or less", "the film 30 minutes or less", {}],
    ["30 minutes or less movie", "30 minutes or less movie", {}],
    ["30 minutes or less from 2011", "30 minutes or less", { from: "2011", to: "2011" }],
    ["88 Minutes", "88 Minutes", {}],
    ["127 Hours", "127 Hours", {}],
    ["48 Hrs.", "48 Hrs.", {}],
    ["films over 2 hours", "films over 2 hours", {}],
    ["not under 90 minutes", "not under 90 minutes", {}],
    ["films no less than 90 minutes", "films no less than 90 minutes", {}],
    ["no shorter than 90 minutes", "no shorter than 90 minutes", {}],
    ["nothing under 90 minutes", "nothing under 90 minutes", {}],
    ["no films under 90 minutes", "no films under 90 minutes", {}],
    ["sleeping less than 4 hours a night", "sleeping less than 4 hours a night", {}],
    ["a man with under 60 minutes remaining", "a man with under 60 minutes remaining", {}],
    ["a man with under 60 minutes", "a man with under 60 minutes", {}],
    ["a heist that takes under 10 minutes", "a heist that takes under 10 minutes", {}],
    ["he dies under 90 minutes into the flight", "he dies under 90 minutes into the flight", {}],
    ["a heist done in under 60 minutes", "a heist done in under 60 minutes", {}],
    ["a man with less than 2 hours to live", "a man with less than 2 hours to live", {}],
    ["less than an hour to save the city", "less than an hour to save the city", {}],
    ["under 2 hours or under 90 minutes", "under 2 hours or under 90 minutes", {}],
    ["films under 0 hours", "films under 0 hours", {}],
  ])("reads %j", (typed, words, filters) => {
    expect(readQuery(typed, OPTIONS, 2026)).toEqual({ words, filters });
  });

  it("reads a long run of dots without freezing the page", () => {
    const typed = `chefs${".".repeat(28)}x`;
    const started = performance.now();
    expect(readQuery(`${typed} since 2010`, OPTIONS, 2026)).toEqual({ words: typed, filters: { from: "2010" } });
    expect(performance.now() - started).toBeLessThan(1000);
  });
});

describe("describeSearch", () => {
  it("is the words alone with no filters", () => {
    expect(describeSearch("heist films", {}, null)).toBe("heist films");
  });

  it("adds one filter", () => {
    expect(describeSearch("heists", { year_from: 2001 }, null)).toBe("heists, released 2001 or later");
    expect(describeSearch("heists", { year_to: 1999 }, null)).toBe("heists, released 1999 or earlier");
    expect(describeSearch("heists", { year_from: 1999, year_to: 1999 }, "show")).toBe(
      "heists, released in 1999, shows only",
    );
  });

  it("adds every filter, and leaves out the order", () => {
    const filters = {
      year_from: 1990,
      year_to: 1999,
      min_rating: 7,
      genre: "Crime",
      country: "France",
      age_rating: "PG-13",
      max_minutes: 90,
      sort: "imdb" as const,
    };
    const all =
      "released 1990 to 1999, rated 7 or higher on IMDb, Crime, from France, age rating PG-13, 90 minutes or shorter, films only";
    expect(describeSearch("heist films", filters, "movie")).toBe(`heist films, ${all}`);
    expect(describeSearch("", filters, "movie")).toBe(all);
  });
});
