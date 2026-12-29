import type { RowIdea, RowIdeas } from "@/lib/types";

export function rowIdea(over: Partial<RowIdea> = {}): RowIdea {
  return {
    name: "Crooks and Capers",
    why: "Crime films are watched here far more than their share of the shelves.",
    scope: "everyone",
    media: "movie",
    prompt: "Heist films with a sense of humour.",
    max_runtime: null,
    min_year: null,
    max_year: null,
    show_days: [],
    titles: [{ media: "movie", tmdb_id: 949, title: "Heat", year: 1995, rating_key: 12 }],
    facts: ["Crime films are 9% of the films here but 21% of the films watched, by 6 people."],
    ...over,
  } as RowIdea;
}

export function foundIdeas(over: Partial<RowIdeas> = {}): RowIdeas {
  return {
    run: {
      id: 5,
      status: "ok",
      error: null,
      tokens: 71457,
      started_at: "2026-12-28T01:00:00Z",
      finished_at: "2026-12-28T01:00:35Z",
      steps: [],
    },
    ideas: [rowIdea()],
    found_at: "2026-12-28T01:00:35Z",
    ...over,
  } as RowIdeas;
}
