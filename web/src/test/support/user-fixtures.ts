import type { User } from "@/lib/types";

/**
 * A complete User row, so a new required field on `User` is one edit here rather than one per test
 * file. Pass only what the test is about.
 */
export function makeUser(patch: Partial<User> = {}): User {
  return {
    manage_sharing: true,
    email_picks: null,
    email_address: "",
    shown_name: "",
    id: 1,
    username: "sarah",
    slug: "sarah",
    user_type: "shared",
    restricted: false,
    enabled: true,
    cold_start: false,
    history_depth: 0,
    last_run_at: null,
    request_tag: "",
    requested_by_tag: "",
    seerr_user_id: 0,
    picks_watched_30d: null,
    last_pick_watched_at: null,
    nickname: "",
    friendly_name: "",
    display_name: "",
    avatar_url: "",
    plex_account_id: 0,
    restriction_profile: "",
    unhidden_rows: 0,
    departed: false,
    prefs: {},
    called: calledFrom(patch.username ?? "sarah", patch.display_name ?? ""),
    ...patch,
  };
}

/** What the server would answer with the two settings as they start: rows "shortlist", emails "username". */
function calledFrom(username: string, displayName: string): User["called"] {
  const owner = { name: displayName || username, source: "username" };
  return {
    screens: { ...owner, order: ["nickname", "tautulli", "username"] },
    rows: { ...owner, order: ["shown_name", "nickname", "tautulli", "username"] },
    emails: { name: username, source: "username", order: ["shown_name", "username"] },
  };
}
