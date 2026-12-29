---
title: How to improve Plex recommendations
description: Which rows to turn on in Manage Recommendations, how to make a smart collection that hides what each person has watched, and what Plex can't do by itself.
heading: How to improve Plex recommendations
updated: 2026-12-29
byline: true
---

Start with **Manage Recommendations** to choose which rows people see, then add a few smart collections. No setting
makes Plex suggest titles because of what someone watched. For that you need
[a row built from their history](plex-recommendations-watch-history.md#recommendations-from-each-persons-history).

This page is about the rows on your own server. **Discover** suggestions are personal, but mostly point at streaming
services.

## What Manage Recommendations does

In Plex Web, open **Settings → Libraries** under your server's name, hover over a library and choose **Manage
Recommendations**. Each row has three boxes:

- **Library Recommended**: the library's own Recommended tab.
- **Home**: your Home screen.
- **Shared Users' Home**: the Home screen of everyone you share with.

Drag rows to change their order. Your choices apply to everyone, and you can't change which titles a built-in row
picks. Use it to hide rows nobody needs, and to move **Recently Added** down if it takes over your Home screen.

Rows worth turning on for Home:

- **Top Unplayed Movies** leaves out what each person has watched.
- **Top Movies in (Genre)** and **Top Movies by (Actor or Director)** keep changing the genre and the name.
- **Popular in Your Libraries** shows what people on your server have been watching. It needs Plex Media Server 1.43.3
  or newer. Its number of weeks is under **Settings → Library**, and 0 turns it off.
- **Seasonal Movies** appears at some times of year. See
  [Christmas and Halloween rows](plex-christmas-halloween-rows.md).

A library's rows reach someone's Home screen only if they have made that library a
[favorite](https://support.plex.tv/articles/manage-favorite-libraries/), the heart beside its name in their Plex app. Older
apps call this pinning. If a friend sees none of your rows, ask them to check that first.

## Other settings worth changing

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

**Unplayed** can mean two things. A smart collection filters either by the server owner's watched marks or by those of
the person looking at it. To choose, edit the collection, open **Advanced** and set **Collection filtering based on** to
**User currently viewing the content**. Then nobody is shown a thriller they've already watched. It needs Plex Media
Server 1.25.6 or newer.

Showing a collection on Home or Recommended needs Plex Pass on the server owner's account.

## What none of this fixes

A smart collection can hide what someone has watched, but it can't learn what they like. Everyone still gets the same
thrillers, in the same order, minus the ones they've seen. No row on the server is built from one person's taste.

Closing that gap means reading each person's watch history, building them a collection from titles
already in your library, and hiding it from every other account with a label restriction on their
share filter.

{% include seo-closing.html shot="rows-crop.webp" shot_w="1560" shot_h="918"
   shot_alt="The Rows page: a Picked for You row, a Because you watched row, a Watch it again row and a shared Popular on this server row."
   shot_caption="Four kinds of row on one server. Each is built per person except Popular on this server." %}

## Related

- [Plex watch history](plex-recommendations-watch-history.md): where to see it, and building rows from it
- [Per-user collections](plex-per-user-collections.md)
- [Plex recommendation tools compared](plex-recommendation-tools.md)
