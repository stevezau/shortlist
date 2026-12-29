---
title: Christmas and Halloween rows in Plex
description: Plex shows its own Seasonal Movies row at some times of year. To choose the films and the dates yourself, make a collection by hand, or let Kometa, Agregarr or Shortlist show and hide one for you.
heading: How to get Christmas and Halloween rows in Plex
updated: 2026-12-29
byline: true
---

Plex may already do some of this. Movie libraries have a **Seasonal Movies** row that can appear in December, and
at other times such as the Academy Awards. You can turn it on or off, but not choose its films or its dates.

For a row you control, you need a collection. Showing one on the Home screen needs Plex Pass on the server owner's
account.

| What you want                                             | Use                                             |
| --------------------------------------------------------- | ----------------------------------------------- |
| One row this month, and you'll remember to take it down   | [A collection by hand](#make-one-by-hand)       |
| You already run Kometa                                    | [Its seasonal defaults](#kometa)                |
| You already run Agregarr                                  | [A date range on a collection](#agregarr)       |
| Films chosen for each person, shown and hidden by date    | [A Shortlist seasonal row](#shortlist)          |

## Plex's Seasonal Movies row

In Plex Web, open **Settings → Libraries** under your server's name, hover over the movie library and choose **Manage
Recommendations**. Find **Seasonal Movies** and tick **Home** for yourself and **Shared Users' Home** for everyone else. Both are on unless someone changed them.

If it's on and nothing shows, Plex has no seasonal row for you at the moment. Also check that the library is a
[favorite](https://support.plex.tv/articles/manage-favorite-libraries/) in your Plex app, or pinned in an older one. Plex
shows a library's rows on Home only to people who have done that.

## Make one by hand

1. In the movie library, tick the films you want with the circle on each poster.
2. From the **Add To** menu choose **Add to Collection**, and name it, for example "Christmas films".
3. Open the collection's **⋮** menu, choose **Visible On**, then pick **Home** and **Shared Users' Home**.
4. In January, open **Visible On** again and untick them.

Plex's help pages describe no way to give a collection start and end dates, so step 4 is yours to remember. The
collection keeps its films for next year.

## Kometa

[Kometa](https://kometa.wiki/en/latest/defaults/movie/seasonal/) comes with collections for 19 occasions. Add this to
the movie library in its config file:

```yaml
collection_files:
  - default: seasonal
    template_variables:
      visible_home: true
      visible_shared: true
```

Halloween runs through October and Christmas through December. Out of season Kometa deletes the collection, and it
builds it again next year. To change the dates, add a line such as
`schedule_christmas: range(11/24-12/31)` under `template_variables`.

Kometa checks dates when it runs, so schedule it daily. Everyone on the server gets the same films.

## Agregarr

In [Agregarr](https://agregarr.org/docs/options/time-restrictions/), untick **Always Active** on a collection and add a
date range, written day first, such as `01-12` to `31-12`. Out of season it can remove the collection or only hide it.
It checks on every sync, which is every 12 hours by default.

## Shortlist

A [seasonal row](guides/rows/seasonal.md) in [Shortlist](https://github.com/stevezau/shortlist) can be different for each
person. It leads with the season's films closest to what they watch, so someone who likes thrillers gets Die Hard
before a Christmas romance. Or make it one shared row of the season's films most watched on your server.

Christmas, Halloween and Valentine's Day are built in. You can add twenty more occasions, such as Thanksgiving, or
your own dates. The row appears at midnight on its first day and is hidden after its last.

1. On **Rows**, press **Add a row** and pick the **Seasonal** template.
2. Christmas, Halloween and Valentine's Day start ticked. Untick any you don't want.
3. The row starts **Shared**. For films chosen for each person, switch it to **Per person**. Then save, and the next run
   builds it.

It only uses films already in your library. Shortlist runs in Docker and is free:
[Getting started](getting-started.md).

<figure class="shot">
  <img src="{{ '/images/seasonal-row.webp' | relative_url }}" width="794" height="877" loading="lazy"
       alt="A row named after its season. Valentine's Day, Halloween and Christmas are ticked, each with the dates it shows, above a strip of the year with the three periods marked.">
  <figcaption>A seasonal row in Shortlist's row editor. Pictures here are from a test library.</figcaption>
</figure>

## Related

- [How to pick a film for a group](plex-movie-night.md)
- [How to improve Plex recommendations](improve-plex-recommendations.md)
- [Make a collection visible to one user](plex-per-user-collections.md)
