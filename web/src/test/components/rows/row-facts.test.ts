import { describe, expect, it } from "vitest";

import { audienceUsers, libraryWords, reachedUsers } from "@/components/rows/row-facts";
import type { PlexLibrary, User } from "@/lib/types";

const user = (id: number, extra: Partial<User> = {}) =>
  ({ id, enabled: true, prefs: {}, restricted: false, restriction_profile: "", ...extra }) as User;

describe("who a row reaches", () => {
  it("counts nobody whose restriction profile blocks rows, and still lists them in the audience", () => {
    const users = [
      user(1),
      user(2, { restricted: true, restriction_profile: "older_kid" }),
      user(3, { restricted: true }),
      user(4, { enabled: false }),
    ];
    const everyone = { audience: "everyone", audience_user_ids: [] } as const;

    expect(reachedUsers({ ...everyone, audience_user_ids: [] }, users).map((one) => one.id)).toEqual([1, 3]);
    expect(audienceUsers({ ...everyone, audience_user_ids: [] }, users).map((one) => one.id)).toEqual([1, 2, 3]);
  });
});

describe("the libraries a row lands in", () => {
  const LIBRARIES: PlexLibrary[] = [
    { key: "1", title: "Movies", type: "movie", has_clips: true },
    { key: "12", title: "Sports", type: "show", has_clips: false },
    { key: "2", title: "TV Shows", type: "show", has_clips: true },
  ];
  const row = { library_keys: [], media: "both" as const };

  it("names only the libraries with clips for a Titles to ask for row", () => {
    expect(libraryWords({ ...row, trailer_row: true }, LIBRARIES)).toBe("Movies and TV Shows");
  });

  it("names every library of its type for any other row that lists none", () => {
    expect(libraryWords({ ...row, trailer_row: false }, LIBRARIES)).toBe("Movies, Sports and TV Shows");
  });
});
