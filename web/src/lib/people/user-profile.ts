import type { User } from "@/lib/types";
import { profileBlocksRows } from "@/lib/people/user-state";

/** Plex restriction-profile helpers.
 *
 * Lives in `lib/` rather than beside the badge that renders it: a file that exports both components
 * and plain functions breaks Fast Refresh, and this one is imported by two pages that render no
 * badge at all.
 */
/** The human name of a Plex restriction preset, for copy that names what the owner actually set. */
const PROFILE_NAMES: Record<string, string> = {
  little_kid: "Younger Kid",
  older_kid: "Older Kid",
  teen: "Teen",
};

/** The same name from the bare profile key, for data that is not a `User` (the Privacy accounts). */
export function profileLabel(key: string): string {
  return PROFILE_NAMES[key] ?? key;
}

export function profileName(user: User): string {
  return profileLabel(user.restriction_profile ?? "");
}

/** The one tooltip for an account's Restriction Profile. Only a restricted account goes without a row
 *  for it (`profileBlocksRows`), so only that account is told so. */
export function restrictedTitle(user: User): string {
  if (!profileBlocksRows(user)) return `Plex lists a Restriction Profile (${profileName(user)}) for this account.`;
  return `Plex can't apply share filters to an account with a Restriction Profile (${profileName(user)}), so it gets no row. Set the profile to None in Plex to give them one.`;
}

/** A Plex account's kind as the owner reads it — Users and Privacy name it the same way. */
export const USER_TYPE_LABEL: Record<string, string> = { owner: "Owner", managed: "Managed", shared: "Shared" };
