---
title: Make a Plex collection visible to one user
description: Label the collection, exclude that label on every other account, then publish it. The steps in Plex Web, the order that avoids showing it to the wrong people, what can't be hidden, and the work it takes on a bigger server.
heading: How to make a Plex collection visible to only one user
updated: 2026-12-29
byline: true
redirect_from:
  - /plex-per-user-home-screen/
---

Give the collection a label, exclude that label on every other account you share with, then publish it. Plex has no
per-user collections, but it does check these label rules for each account.

You need Plex Pass on the server owner's account and Plex Media Server 1.43.2.10687 or newer. Older versions ignore the
rule on some screens, so other people would see the collection. Your version is under **Settings → General**.

## The manual method

This makes a collection only Alice can see. Do the steps in this order. If you publish first, everyone you share with
can see the collection until you finish.

1. Create the collection and leave it off every screen. Don't use **Visible On** yet.
2. Label it. In Plex Web, open the collection → **Edit** → **Tags** and add a label, such as `picks_alice`. Use a
   prefix nothing else uses, so you can tell your labels from ones Kometa or another tool manages.
3. Hide that label from everyone else. Go to **Settings → Users & Sharing**. For every account except Alice's
   that has the library, edit their library access and add `picks_alice` to **Exclude Labels** in the restrictions. The
   wording shifts between Plex versions.
4. Publish it. In the collection's **⋮** menu choose **Visible On**, then **Shared Users' Home**.
5. Sign in as someone other than Alice, and not as the owner, and check that it's gone from their Home screen and from the
   library's **Collections** tab.

Between steps 2 and 3 the collection is on nobody's Home screen, but it is listed in the library's **Collections** tab.
Keep the gap short.

### Two things to watch out for

The server owner can't be restricted, so you see every labelled collection whatever you do. Plex also refuses label
restrictions on an account with a restriction profile (Younger Kid, Older Kid or Teen), so you can't hide the collection
from that account.

Movies and TV need separate rows. A collection lives in one library, and Plex keeps label
restrictions for a movie library and a TV library as two separate settings. A private row of films
and one of shows is two collections with the same label. A collection holding the wrong type for its
library matches neither setting, so it can't be hidden from anyone.

### If you do it with a script

Plex stores a share filter as one string for movies and one for TV, like:

```
contentRating!=R|label!=picks_bob,picks_carol
```

Read what is there and add your label to the `label!=` list. Overwriting the string
removes someone's parental-control restriction or another tool's rules. Leave every other condition
as it was, and note the original values before your first change so you can restore them.

## The work it takes on a bigger server

Each private row needs an exclusion on every other account. For **n** people with one row each,
that's **n × (n−1)** entries to maintain:

| People | Entries to maintain |
| ------ | ------------------- |
| 3      | 6                   |
| 10     | 90                  |
| 20     | 380                 |
| 40     | 1,560               |

Someone new on the server means a change to every existing share. Films and shows are separate collections, so having both
doubles it.

## Why there is no direct setting

Plex collections belong to a library, not to a person. Everyone with access to a library sees every collection in it,
and the menus that look like they would help apply to everybody:

- **Manage Recommendations** sets which rows appear, and in what order, for you and for all shared users together.
- **Visible On** publishes a collection to your own Home screen, everyone else's, or both. It can't name one person.
- Managed users have their own watch history and content restrictions. Those can hide a label, which is
  what the method above uses.
- Each person can pin and reorder libraries in their own app. That moves whole libraries, not one row.

{% include seo-closing.html shot="two-account.webp" shot_w="1440" shot_h="811"
   shot_alt="Two Plex Homes on one server side by side. Sarah's shows Movies and TV Shows Picked for You and lists Jess's 2 rows and Mike's row as not on this Home; Mike's shows TV Shows Picked for You and lists Jess's and Sarah's rows as not on his."
   shot_caption="Each Home read with that account's own Plex token on a test server, drawn side by side: neither person's Home carries the other's row." %}

## Related

- [How to improve Plex recommendations](improve-plex-recommendations.md): the settings to change first
- [Plex watch history](plex-recommendations-watch-history.md#recommendations-from-each-persons-history): choosing titles for one person
- [Plex recommendation tools compared](plex-recommendation-tools.md): which project fits which server
- [FAQ: how is this private?](faq.md#how-is-this-private-plex-doesnt-have-per-user-collections)
- [Getting started](getting-started.md): install and the setup wizard
- [Reference](reference.md): settings, the API, and how Shortlist decides things
