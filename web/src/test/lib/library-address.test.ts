import { describe, expect, it } from "vitest";

import { filterTags, requestIn, saidIn, searchedIn } from "@/lib/library-address";
import type { LibraryFilterOptions } from "@/lib/types";

const OPTIONS: LibraryFilterOptions = {
  genres: ["Crime", "Drama"],
  age_ratings: ["R"],
  countries: ["France"],
  year_min: 1950,
  year_max: 2026,
  rated: 1,
};
const at = (search: string) => new URLSearchParams(search);

describe("requestIn", () => {
  it.each([
    ["the words as typed, filters read from them included", "say=crime+rated+above+7&rating=7&genre=Crime", "crime rated above 7"],
    ["a filter picked from a menu as well", "say=crime+rated+above+7&rating=7&genre=Crime&length=90", "crime rated above 7, 90 minutes or shorter"],
    ["only what is left once a typed one is taken off", "say=crime+rated+above+7&genre=Crime&from=1995", "released 1995 or later, Crime"],
    ["the new value once a typed one is changed", "say=heists+rated+above+7&q=heists&rating=8", "heists, rated 8 or higher on IMDb"],
    ["plain words", "q=slow+sad+heists", "slow sad heists"],
    ["not films or shows, which go beside it", "q=slow+sad+heists&media=show", "slow sad heists"],
    ["enough for the API when little was typed", "q=funny", "Something to watch: funny"],
  ])("is %s", (_what, search, request) => {
    expect(requestIn(at(search), OPTIONS)).toBe(request);
  });

  it("stays within the API's limit", () => {
    expect(requestIn(at(`q=${"slow ".repeat(900)}`), OPTIONS)).toHaveLength(2000);
  });
});

describe("searchedIn", () => {
  it("is the same search in another order, with an answer, or from a look at the titles like one", () => {
    const search = searchedIn(at("q=heists&for=3&genre=Crime"));
    expect(searchedIn(at("genre=Crime&q=heists&for=3&sort=imdb&run=5&like=movie-1&of=Heat"))).toBe(search);
  });

  it.each(["q=heists&genre=Crime", "q=heists&for=4&genre=Crime", "q=heists&for=3&genre=Crime&media=show"])(
    "is another search with %s",
    (other) => {
      expect(searchedIn(at(other))).not.toBe(searchedIn(at("q=heists&for=3&genre=Crime")));
    },
  );
});

describe("filterTags", () => {
  it("names every filter, with what taking it off clears", () => {
    const tags = filterTags(at("media=movie&genre=Crime&country=France&age=R&from=1990&to=1999&rating=7.5&length=120&sort=imdb"));
    expect(tags).toEqual([
      { name: "Films", keys: ["media"] },
      { name: "Crime", keys: ["genre"] },
      { name: "From France", keys: ["country"] },
      { name: "Rated R", keys: ["age"] },
      { name: "1990 to 1999", keys: ["from", "to"] },
      { name: "IMDb 7.5 or higher", keys: ["rating"] },
      { name: "120 minutes or shorter", keys: ["length"] },
    ]);
  });

  it.each([
    ["from=2024", "2024 or later"],
    ["to=1999", "1999 or earlier"],
    ["from=2024&to=2024", "2024"],
    ["media=show", "Shows"],
  ])("says %s as %s", (search, name) => {
    expect(filterTags(at(search)).map((tag) => tag.name)).toEqual([name]);
  });

  it("has none for a search by words", () => {
    expect(filterTags(at("q=heat&for=3&sort=imdb"))).toEqual([]);
  });
});

it("shows what was typed, and an older address by its words", () => {
  expect(saidIn(at("say=80s+shows&media=show&from=1980"))).toBe("80s shows");
  expect(saidIn(at("q=heat"))).toBe("heat");
  expect(saidIn(at("genre=Crime"))).toBe("");
});
