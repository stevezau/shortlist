---
title: Make a Plex collection visible to one user
description: Plex has no per-user collections or per-user home screen rows, but label restrictions on share filters get you there. What managed users, pinned sources and published collections change, the manual steps, the ordering mistake that leaks, and what it costs at your server's size.
heading: How to make a Plex collection visible to only one user
updated: 2026-12-02
byline: true
redirect_from:
  - /plex-per-user-home-screen/
---

Plex has no per-user collections, but it has label restrictions. Give the collection a label, then
tell every other account to exclude that label. The collection is then hidden from every other
supported account. The [server owner and some restriction profiles](#two-things-to-watch-out-for) are
exceptions.

You need Plex Pass on the admin account and Plex Media Server 1.43.2.10687 or newer. Label hiding
works on the Home and Recommended shelves from 1.43.1 and on Related rows from 1.43.2.10687. On an older
server the exclusion is ignored on those shelves and the collection leaks. Check your version under
**Settings → General**. Older forum threads saying this can't be done predate the fix.

## Why there is no direct setting

Plex collections belong to a library, not to a user. Everyone with access to a library sees every
collection in it. What Plex does have is a per-share content filter, which can restrict what a person
sees by rating, genre or label. Plex evaluates labels per account, so you hide the collection from
everyone else.

## What the admin and each account control

Managed users (Settings → Users & Sharing) get separate watch history and content restrictions, but
they see the same library shelves as everyone else.

**Manage Recommendations** (library → **Manage Recommendations**) sets which rows appear on the
Recommended shelf and in what order, for everybody.

Publishing a collection promotes it to Home or Recommended for every shared user who can see
that library. The publishing screen has no per-account targeting.

Each user can pin libraries and reorder them in their own sidebar, but they all choose from the same
rows. Nobody can make a row with different titles for different people through the Plex UI.

## The manual method

For a single collection shared with a single person:

1. Label the collection. In Plex Web, open the collection → **Edit** → **Tags** → add a label,
   such as `picks_alice`. Use a prefix nothing else uses, so you can tell your labels from ones Kometa
   or another tool manages.
2. Exclude that label from everyone else. Go to **Settings → Users & Sharing**. For every other
   account with access to that library, edit their library access and add `picks_alice` to **Exclude
   Labels** under the per-library restrictions. The wording shifts between Plex versions.
3. Leave Alice's own share alone. She is the one person who should not have the exclusion.

Alice sees the collection and nobody else does.

### Two things to watch out for

The server owner can't be restricted. Plex doesn't apply share filters to the admin account, so
you see every labelled collection on the server whatever you do. Check your work from a non-owner
test account.

Movies and TV need separate rows. A collection lives in one library, and Plex keeps label
restrictions for a movie library and a TV library as two separate settings. A private row of films
and one of shows is two collections with the same label. A collection holding the wrong type for its
library matches neither setting, so it can't be hidden from anyone.

## Order matters, or it leaks

Creating the collection and then adding the exclusions leaves a window where the collection is
visible on the Home screen of everyone you share with. On a server with 40 users, 39 people can see
a row built from someone else's viewing. Plex clients cache shelves, so fixing it a minute later
doesn't always un-show it.

The safe order:

1. Create the collection unpromoted, so it is on no shelf.
2. Label it.
3. Merge the `label!=` exclusion into every other account's share filter.
4. Promote it to Home or Recommended.

Keep the gap between steps 1 and 3 short. An unpromoted collection is off every shelf, but it is
still listed in the library's **Collections** tab for any account whose filter doesn't exclude it
yet.

### Merge the filter, never rebuild it

Plex stores a share filter as one string per library, like:

```
contentRating!=R,label!=picks_bob,label!=picks_carol
```

Read what is there and add your label alongside the `label!=` entries. Overwriting the string
removes someone's parental-control restriction or another tool's rules. Leave every other condition
as it was, and note the original values before your first change so you can restore them.

## What it costs at your server's size

Each private row needs an exclusion on every other account. For **n** users with one row each,
that's **n × (n−1)** share-filter entries:

| Users | Filter entries to maintain |
| ----- | -------------------------- |
| 3     | 6                          |
| 10    | 90                         |
| 20    | 380                        |
| 40    | 1,560                      |

Adding a user touches every existing share. Films and shows are separate collections, so a second
row type doubles it. Every nightly rebuild walks the whole matrix again.

{% include seo-closing.html shot="two-account.webp" shot_w="1440" shot_h="811"
   shot_alt="Two Plex Homes on one server side by side. Sarah's shows Movies and TV Shows Picked for You and lists Jess's 2 rows and Mike's row as not on this Home; Mike's shows TV Shows Picked for You and lists Jess's and Sarah's rows as not on his."
   shot_caption="Each Home read with that account's own Plex token on a test server, drawn side by side: neither person's Home carries the other's row." %}

## Related

- [How to improve Plex recommendations](improve-plex-recommendations.md): the settings to change first
- [Plex how-to](plex-how-to.md#build-rows-from-watch-history-yourself): where the titles in the row come from
- [Plex recommendation tools compared](plex-recommendation-tools.md): which project fits which server
- [FAQ: how is this private?](faq.md#how-is-this-private-plex-doesnt-have-per-user-collections)
- [Getting started](getting-started.md): install and the setup wizard
- [Reference](reference.md): settings, the API, and how Shortlist decides things
