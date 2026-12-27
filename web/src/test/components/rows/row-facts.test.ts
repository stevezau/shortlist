import { describe, expect, it } from "vitest";

import { audienceUsers, reachedUsers } from "@/components/rows/row-facts";
import type { User } from "@/lib/types";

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
