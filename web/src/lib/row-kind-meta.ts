/**
 * The row kinds and their copy (design `.claude/docs/row-editor-cleanup-design.md` §3), shared by
 * the editor's kind picker and the new-row gallery so the two cannot drift.
 *
 * A leaf module on purpose: `row-kinds.ts` imports `row-templates.ts` for its template names, so the
 * gallery reading this copy from `row-kinds.ts` would be a circular import that breaks depending on
 * which module loads first.
 */

export type RowKind = "picked" | "byw" | "again" | "requests" | "watchlist" | "seasonal" | "popular";

/** How a row is filled. A seasonal row has one of these too; every other row's fill is its kind. */
export type RowFill = Exclude<RowKind, "seasonal">;

export interface RowKindChoice {
  kind: RowKind;
  /** Read only when `kind` is "seasonal"; any other kind is its own fill. */
  fill: RowFill;
}

export interface KindMeta {
  title: string;
  /** One line on what viewers see. */
  description: string;
}

/** The picker's order. */
export const ROW_KINDS: readonly RowKind[] = ["picked", "byw", "again", "requests", "watchlist", "seasonal", "popular"];

/** Every fill, in the picker's order. */
export const ROW_FILLS: readonly RowFill[] = ["picked", "byw", "again", "requests", "watchlist", "popular"];

/**
 * The Seasonal block's "How it's filled" order. A requests or watchlist row is never seasonal — a title
 * lands when it lands, and the API refuses the pair — so those fills are left out.
 */
export const SEASONAL_FILLS: readonly RowFill[] = ROW_FILLS.filter(
  (fill) => fill !== "requests" && fill !== "watchlist",
);

export const KIND_META: Readonly<Record<RowKind, KindMeta>> = {
  picked: {
    title: "Picked for You",
    description: "New titles matched to their taste.",
  },
  byw: {
    title: "Because you watched",
    description: 'More like one thing they watched recently. Named after it, like "Because you watched Dune".',
  },
  again: {
    title: "Watch it again",
    description: "Favourites they've already finished, ready to rewatch.",
  },
  requests: {
    title: "Your requests",
    description: "Titles they requested in Overseerr that are now on Plex.",
  },
  watchlist: {
    title: "From your watchlist",
    description: "Titles on their Plex watchlist that are now in your library.",
  },
  seasonal: {
    title: "Seasonal",
    description:
      "Shows only during seasons you pick (Halloween, Christmas, your own). Filled any of the ways above.",
  },
  popular: {
    title: "Popular on this server",
    description: "What many people here are watching. One shared row.",
  },
};

export const FILL_META: Readonly<Record<RowFill, KindMeta>> = {
  picked: KIND_META.picked,
  byw: KIND_META.byw,
  again: KIND_META.again,
  requests: KIND_META.requests,
  watchlist: KIND_META.watchlist,
  popular: KIND_META.popular,
};

export const KIND_GROUP: Readonly<KindMeta> = {
  title: "What kind of row is this?",
  description:
    "Pick a kind; the settings below change to match. Switching later shows a preview of the changes.",
};

/**
 * An AI row (#138): filled from a theme the AI wrote once from the owner's description. Not in
 * `KIND_META` or the picker's list: a row can't be switched into it (it needs a theme first), so it
 * is chosen from the gallery's "AI" group, and the editor shows it as a fixed row type.
 */
export const AI_KIND_META: Readonly<KindMeta> = {
  title: "AI row",
  description:
    "Describe the row in your own words. The AI writes the list once. Each run picks from it per person, with no more AI.",
};
