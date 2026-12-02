import { Badge } from "@/components/ui/badge";
import { profileName } from "@/lib/user-profile";
import type { User } from "@/lib/types";

/**
 * What KIND of Plex account this is. Every user has one, so this always renders something — a
 * "Type" column that showed "owner" for one person and an em dash for everyone else read as
 * "unknown", when the answer was simply "a shared user", which is the ordinary case.
 */
function UserTypeBadge({ user }: { user: User }) {
  if (user.user_type === "owner") {
    return (
      <Badge
        variant="outline"
        title="Server owner. Plex cannot hide rows from this account, so it sees every row."
      >
        Owner
      </Badge>
    );
  }
  if (user.user_type === "managed") {
    return (
      <Badge
        variant="secondary"
        title="A Plex Home profile managed from your account (for example a child profile). It has no Plex login of its own."
      >
        Managed
      </Badge>
    );
  }
  return (
    <Badge
      variant="secondary"
      title="Someone you've shared this server with, using their own Plex account."
    >
      Shared
    </Badge>
  );
}

/**
 * Only for an account Plex genuinely hides everything from — one with a parental PRESET.
 *
 * `restricted` alone is true for every Plex Home managed account, preset or not, so badging on it
 * told people with an ordinary Home user that Plex was hiding content from them when it wasn't, and
 * greyed out their enable toggle for no reason (#20).
 */
function RestrictedBadge({ user }: { user: User }) {
  if (!user.restriction_profile) return null;
  return (
    <Badge
      variant="outline"
      className="text-muted-foreground"
      title={`Plex Restriction Profile: ${profileName(user)}. Plex refuses share filters for profiled accounts, so no row is built. Set the Restriction Profile to None in Plex to enable recommendations.`}
    >
      Restriction: {profileName(user)}
    </Badge>
  );
}

/**
 * The owner asked Shortlist to leave this account's Plex sharing settings alone.
 *
 * A setting, not a fault, so it is deliberately not `destructive` — but it is never silent either:
 * this account can see other people's rows, and hidden state that changes who sees what is exactly
 * the kind that gets forgotten and then reported as a leak.
 */
export function SharingUntouchedBadge({ user }: { user: User }) {
  if (user.manage_sharing) return null;
  return (
    <Badge
      variant="outline"
      title="Sharing is left alone: no share filter is added, so they can see other people's rows unless their own Plex restrictions stop them."
    >
      Sharing untouched
    </Badge>
  );
}

/**
 * Not a type — a STATE, and a temporary one: this person has too little watch history to
 * personalise from, so their row is built from popular titles until they've watched more. Shown
 * beside their watch history, where it explains the number sitting next to it.
 */
export function ColdStartBadge({ user }: { user: User }) {
  if (!user.cold_start) return null;
  return (
    <Badge
      variant="warning"
      // A two-word pill broken over two lines reads as two pills; the line around it wraps instead.
      className="whitespace-nowrap"
      title="Not enough watch history yet. Settings → Defaults → Refresh & variety decides what their rows show until then. A Your requests row is unaffected."
    >
      Little history
    </Badge>
  );
}

/**
 * Type + state together, for the places that show one compact summary of a person (the dashboard
 * card and their own page). The Users table splits them across its own columns instead, so each
 * sits under the heading that describes it.
 */
export function UserBadges({ user }: { user: User }) {
  return (
    <>
      <UserTypeBadge user={user} />
      <RestrictedBadge user={user} />
      <ColdStartBadge user={user} />
    </>
  );
}

/**
 * Plex no longer lists this account.
 *
 * `enabled=false` was carrying two unrelated meanings — the owner switched them off, or they lost
 * access to the server — and the list rendered both identically, so a departed account was an
 * unexplained row with no action attached to it. This is the difference, and it is what puts the
 * Remove control beside them.
 */
export function DepartedBadge({ user }: { user: User }) {
  if (!user.departed) return null;
  return (
    <Badge
      variant="outline"
      title="Removed from Plex, so their rows are gone. Remove them here to delete their pick history."
    >
      Left the server
    </Badge>
  );
}
