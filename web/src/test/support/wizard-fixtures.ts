import type { Collection, CollectionBody, RunDetail, User, WizardFacts } from "@/lib/types";

export function wizardFacts(over: Partial<WizardFacts> = {}): WizardFacts {
  return {
    people: 48,
    home_people: 2,
    films: 9900,
    shows: 4500,
    watched_by_two: 91,
    watched_by_three: 40,
    watchlists: 43,
    next_season: { name: "Valentine's Day", emoji: "💘", starts: "2027-01-15", day: "2027-02-14" },
    ai: true,
    ...over,
  };
}

export const DEFAULT_ROW = {
  id: 1,
  slug: "picked",
  name: "✨ {library_name} Picked for You",
  build: "per_person",
  enabled: true,
  theme_id: null,
  theme_mode: "fixed",
  seasons: [],
  ends_at: null,
} as unknown as Collection;

/** A row as the server answers a create: between seasons if it is seasonal. */
export function madeRow(body: CollectionBody, id: number): Collection {
  const seasonal = (body.seasons?.length ?? 0) > 0;
  return {
    ...body,
    id,
    slug: `row-${id}`,
    ends_at: null,
    season_status: seasonal ? { showing: null, next: { name: "V", emoji: "💘", starts: "2027-01-15", ends: "2027-02-14" } } : null,
  } as unknown as Collection;
}

export function wizardUser(id: number, name: string, depth: number): User {
  return {
    id,
    slug: name.toLowerCase(),
    username: name.toLowerCase(),
    display_name: name,
    enabled: true,
    departed: false,
    prefs: {},
    restricted: false,
    restriction_profile: "",
    history_depth: depth,
  } as unknown as User;
}

const entry = (slug: string, title: string, film: string) => ({
  row_slug: slug,
  row_title: title,
  library_key: "1",
  library_title: "Movies",
  added: [],
  removed: [],
  kept: [],
  deleted: [],
  created: true,
  picks: [{ rank: 1, rating_key: 7, title: film, reason: "" }],
});

export const titlesEntry = entry;

export function dryRun(over: Partial<Pick<RunDetail, "users" | "shared_rows" | "status" | "error" | "finished_at">>): RunDetail {
  return {
    status: "ok",
    error: null,
    finished_at: "2026-12-28T00:00:00Z",
    users: [],
    shared_rows: [],
    ...over,
  } as unknown as RunDetail;
}
