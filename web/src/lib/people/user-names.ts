/** What the app calls this person: the owner's nickname, else the name Tautulli knows them by, else the username. */
export function personName(user: { display_name?: string | null; username: string }): string {
  return user.display_name || user.username;
}

/** Sorts people by the name shown, ignoring capitals. */
export function byName(a: Parameters<typeof personName>[0], b: Parameters<typeof personName>[0]): number {
  return personName(a).localeCompare(personName(b), undefined, { sensitivity: "base" });
}

/** Turn a Plex username into the name the rest of the app calls that person. */
export type DisplayNameLookup = (username: string) => string;

/**
 * A username → display-name resolver, ignoring letter case as Plex does. Takes the users list, or any
 * list carrying both names; where two entries share a username, the later one wins.
 *
 * Some payloads carry a bare Plex username where the UI wants a person: the Requests inbox stores
 * `wanters`/`why[].user` as `UserProfile.username` (`engine/rows/demand.py`), which is the raw Plex login.
 * Everywhere else the app shows `display_name || username` — the owner's nickname, else the name
 * Tautulli knows them by, else the username (`User.display_name`). This closes that gap client-side,
 * from a list the page already has.
 *
 * A username with no match resolves to itself: someone removed from the server, or a row queued
 * before they were synced, must still read as a person rather than as a blank.
 */
export function displayNameLookup(
  people: readonly { username: string; display_name?: string | null }[] | undefined,
): DisplayNameLookup {
  const byUsername = new Map<string, string>();
  for (const person of people ?? []) {
    if (person.username) {
      byUsername.set(person.username.toLowerCase(), personName(person));
    }
  }
  return (username) => byUsername.get(username.toLowerCase()) || username;
}
