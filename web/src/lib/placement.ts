import { joinList } from "@/lib/format";
import type { CollectionInput, Placement, PlexLibrary, User } from "@/lib/types";
import { personName } from "@/lib/user-names";

/** A row targets a library when it lists it, or (when it lists none) any library of its media type. */
export function targetsLibrary(
  library: PlexLibrary,
  libraryKeys: string[],
  media: CollectionInput["media"],
): boolean {
  const mediaMatch = media === "both" || library.type === media;
  return libraryKeys.length === 0
    ? mediaMatch
    : libraryKeys.includes(library.key);
}

/** Where a row shows, in words. `Placement` has FOUR values — the "off" arm was missing, so a row
 *  hidden from every shelf was badged "Shows on: Home & Library": a confident, specific, false claim
 *  about who can see it. */
export function placementLabel(placement: Placement): string {
  switch (placement) {
    case "home":
      return "Home";
    case "library":
      return "Library";
    case "off":
      return "Nowhere";
    case "both":
      return "Home & Library";
  }
}

/** Decode/encode one audience's placement as its two independent surface flags. All four
 *  combinations are representable — "off" is a real state, not a fallback to Library. */
export function hasLibrary(p: Placement): boolean {
  return p === "both" || p === "library";
}

export function hasHome(p: Placement): boolean {
  return p === "both" || p === "home";
}

export function encode(library: boolean, home: boolean): Placement {
  if (library && home) return "both";
  if (home) return "home";
  if (library) return "library";
  return "off";
}

/** The owner's display name, for labelling the "Just me" column with the account it actually means.
 *  Null while the roster is still loading — the column then reads "Just me" with no subtitle rather
 *  than flashing a wrong name. */
export function ownerName(users: User[]): string | null {
  const owner = users.find((user) => user.user_type === "owner");
  return owner ? personName(owner) || null : null;
}

/** Everyone who isn't the owner. Counts the whole roster, enabled or not — this labels who the
 *  column is ABOUT, not who a run will reach. */
export function othersCount(users: User[]): number {
  return users.filter((user) => user.user_type !== "owner").length;
}

/** "a", "a and b", "a, b and c" — for reading a placement back as a sentence. */
export const joinPhrases = joinList;

function surfaces(home: boolean, library: boolean, whose: string): string {
  return joinPhrases(
    [
      home ? `${whose} Home screen` : "",
      library ? `${whose} Recommended shelf` : "",
    ].filter(Boolean),
  );
}

/**
 * The toggles restated as the outcome they produce. Without this the grid only describes Plex's
 * flags, leaving "what did I just do to this row" to be inferred from four switches and an essay.
 */
export function placementSummary(
  ownerLibrary: boolean,
  ownerHome: boolean,
  friendsLibrary: boolean,
  friendsHome: boolean,
  isShared: boolean,
): string {
  if (isShared) {
    const where: string[] = [];
    if (ownerHome && friendsHome) where.push("everyone’s Home screen");
    else if (ownerHome) where.push("your Home screen");
    else if (friendsHome) where.push("everyone else’s Home screen");
    if (ownerLibrary || friendsLibrary) where.push("the Recommended shelf");
    return `This row shows on ${joinPhrases(where)}.`;
  }

  const yours = surfaces(ownerHome, ownerLibrary, "your");
  const theirs = surfaces(friendsHome, friendsLibrary, "their");
  const first = yours
    ? `Your row shows on ${yours}.`
    : "Your row doesn’t claim a shelf.";
  const second = theirs
    ? `Everyone else’s row shows on ${theirs}.`
    : "Everyone else’s row doesn’t claim a shelf.";
  return `${first} ${second}`;
}

/** The surfaces a placement turns on, as a phrase; null when it claims none. */
function surfacesOn(placement: Placement): string | null {
  const surfaces = [
    hasHome(placement) ? "the Home screen" : "",
    hasLibrary(placement) ? "the Recommended shelf" : "",
  ].filter(Boolean);
  return surfaces.length > 0 ? joinPhrases(surfaces) : null;
}

/**
 * The placement read back as what each side sees: the people who get the row, and the owner.
 *
 * A shared row is one collection with one Recommended flag, on when either half asks for it
 * (`RowSpec.show_library`); only the two Home flags are each side's own.
 */
export function placementColumns(
  placement: Placement,
  placementFriends: Placement,
  isShared: boolean,
): { theirs: string; yours: string } {
  if (isShared) {
    const shelf = hasLibrary(placement) || hasLibrary(placementFriends);
    const shared = (side: Placement) => {
      const where = surfacesOn(encode(shelf, hasHome(side)));
      return where
        ? `The shared row on ${where}.`
        : "The shared row doesn’t claim a shelf. It sits in the library’s Collections tab.";
    };
    return { theirs: shared(placementFriends), yours: shared(placement) };
  }
  const theirs = surfacesOn(placementFriends);
  const yours = surfacesOn(placement);
  return {
    theirs: theirs
      ? `Their own row on ${theirs}.`
      : "Their row doesn’t claim a shelf. It sits in the library’s Collections tab.",
    yours: [
      yours ? `Your own row on ${yours}.` : "Your row doesn’t claim a shelf.",
      // Their Recommended flag puts their rows on the shelf the owner looks at too.
      hasLibrary(placementFriends) ? "Everyone else’s rows show on your Recommended shelf too." : "",
      "Plex shows you every person’s row in the library’s Collections tab, and never on your Home screen.",
    ]
      .filter(Boolean)
      .join(" "),
  };
}
