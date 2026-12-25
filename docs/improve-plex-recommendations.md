---
title: How to improve Plex recommendations
description: What the Manage Recommendations menu changes, which Plex settings are worth touching, how far smart collections get you, and what to do when none of it helps.
heading: How to improve Plex recommendations
updated: 2026-12-02
byline: true
---

Most of what people try (reordering rows, toggling Manage Recommendations, rebuilding metadata) changes
which rows appear, not what is in them. Plex's library rows are not personalised, so no setting makes
them better at suggesting things to a particular person.

Rows on your own server (Recommended, the Home shelf, genre rows) come from the library and look the
same to everyone with access. Discover is the account-level feature, and it is personal but mostly
points at streaming services. See [Plex how-to](plex-how-to.md#what-plex-does-with-watch-history).
This page is about the first kind.

## What Manage Recommendations does

Open a library → **Manage Recommendations**. You get the list of rows on the Recommended shelf, and
you can reorder them, hide them, and choose whether each appears on Home, on the library's
Recommended tab, or both.

It changes which rows exist and their order, for everyone with access to that library. It doesn't
change what is inside them. Use it to hide rows you don't need: if you have no music videos, hide
that row, and if Recently Added dominates your Home, move it down.

## Other settings worth changing

- Hide the rows you never use. This is the fastest visible improvement.
- Turn on "Hide items which are in collections" (library → Edit → Advanced) if your library is
  full of franchises. Twelve Marvel films collapse to one collection poster.
- Check your Discover privacy setting if Discover suggestions look wrong or empty. It lives in
  your Plex account profile, not in server settings, as "recommendations based on watch history and
  ratings". It only affects Discover, not your library rows.
- Rate things. Plex uses ratings in some Discover surfaces. It doesn't use them to rebuild your
  library shelves.
- Fix your metadata. Rows built on genre are only as good as your genre tags. If rows look
  nonsensical, run the match/fix-match tool on titles that matched badly.

## Smart collections

A smart collection is a saved filter that stays current as the library grows, and you can promote it
to Home or Recommended like any other row.

```
Unplayed = true
AND Genre = Thriller
AND Audience Rating >= 7.5
AND Year >= 2015
```

Build a handful ("highly rated thrillers", "under 100 minutes", "90s action", "recently added
documentaries") and your Home shelf gets some shape. For many servers this is enough.

The filter runs against the library, not the person watching, so `Unplayed` means unplayed by the admin
account. Everyone sees the same thriller row, including people who have watched all of it.

## What none of this fixes

- Suggestions of things someone has already seen. Watched state is per account, and library rows are
  not. Only Continue Watching and Up Next follow the person watching.
- Everyone seeing the same suggestions. No setting changes that.
- A row that knows what one person likes. Nothing on the server reads one person's history to build
  them a row.

Closing that gap means reading each person's watch history, building them a collection from titles
already in your library, and hiding it from every other account with a label restriction on their
share filter.

{% include seo-closing.html shot="rows-crop.webp" shot_w="1560" shot_h="918"
   shot_alt="The Rows page: a Picked for You row, a Because you watched row, a Watch it again row and a shared Popular on this server row."
   shot_caption="Four kinds of row on one server. Each is built per person except Popular on this server." %}

## Related

- [Plex how-to: building rows from watch history](plex-how-to.md#build-rows-from-watch-history-yourself)
- [Per-user collections](plex-per-user-collections.md)
- [Plex recommendation tools compared](plex-recommendation-tools.md)
