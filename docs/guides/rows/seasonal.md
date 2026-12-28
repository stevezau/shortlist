---
title: "Seasonal rows"
description: "A seasonal row follows the calendar: Halloween films and horror in October, Christmas films in December, romance before Valentine's Day. Between seasons it is hidden from every Plex screen, and it comes back by itself when its next season opens."
heading: Seasonal rows
updated: 2026-12-26
---

<figure class="shot">
  <picture>
    <source media="(max-width: 600px)" srcset="{{ '/images/rows-crop-sm.webp' | relative_url }}" width="792" height="836">
    <img src="{{ '/images/rows-crop.webp' | relative_url }}" width="1560" height="918" loading="lazy"
         alt="The Rows page: four rows, each with an on/off switch, a Run now button and a more-actions menu, and an Add a row button at the top right.">
  </picture>
  <figcaption>The <strong>Rows</strong> page. <strong>Add a row</strong> opens the page where you pick Seasonal.</figcaption>
</figure>

## Start a seasonal row

Start from the _Seasonal_ template, or choose **Seasonal** as a row's kind in the row editor. Choosing it
ticks every built-in season, and **How it's filled** picks the titles:

- **Per person** (above **Kind of row**): Picked for You, Because you watched or Watch it again.
- **Shared**: the season's most-watched titles, the same for everyone.

Switching between them keeps the seasons and timing. The default row, Your requests and From your watchlist
can't be seasonal.

The template starts **Shared** for **Everyone**, with 15 films watched by at least two people, the three
built-in seasons and a nightly refresh. With little overlapping viewing it can be short or empty: choose
**Per person** instead.

## The seasons

Three seasons are built in, and you can add ready-made ones or make your own. Each row ticks its own.

<div class="table-scroll table--compact">
<table>
<thead>
<tr><th>Season</th><th>Its day</th><th>Shows (defaults)</th><th>What the row holds</th><th>API value</th></tr>
</thead>
<tbody>
<tr><td>Valentine's Day</td><td class="nw">14 Feb</td><td class="nw">15 Jan to 14 Feb</td><td>Films TMDB tags for Valentine's Day, and romance</td><td><code>valentines</code></td></tr>
<tr><td>Halloween</td><td class="nw">31 Oct</td><td class="nw">1 to 31 Oct</td><td>Films TMDB tags for Halloween (not dramas and romances merely set on the night), and horror</td><td><code>halloween</code></td></tr>
<tr><td>Christmas</td><td class="nw">25 Dec</td><td class="nw">25 Nov to 25 Dec</td><td>Films TMDB tags for Christmas: Home Alone and Klaus, and also Die Hard</td><td><code>christmas</code></td></tr>
</tbody>
</table>
</div>

### When a season shows

Set the window with **Built-in seasons show from N days before and stay N days after** (0 to 90 before,
default 30; 0 to 30 after, default 0). When windows overlap, the season coming up next wins. **Only on these
days** under **Placement** narrows it further. Your own seasons have their own timing.

### Your own seasons and ready-made choices

The year strip under the list shows every ticked season and where two overlap.

#### Adding a ready-made season

Open **Add more seasons** and browse or search **Holidays**, **Film days** and **Spotlights**. **Add** saves
the season and ticks it for this row (then save the row). **Customise** lets you change its name, dates or
sources first. Added seasons are available to every Seasonal row.

A film-only season can't be added straight to a TV-only row: use **Customise** to add sources with shows.
Season names must be unique. A name is also refused if it would give a `{season} picks` row the same title as
another row in a shared library. Use **Customise** to rename it.

#### Making your own

Press **Create your own**, give it a name and emoji, and choose when it is:

- a fixed day, such as 17 March (29 February is refused)
- the nth or last weekday of a month, such as the 4th Thursday of November
- a day counted from Easter, up to 63 days either side
- a **Full month**, shown for exactly that calendar month

Except for a full month, set **Shows from N days before / stays N days after** (default 7 and 0).

#### Where its films come from

A season combines up to four sources, and needs at least one. Only titles in your libraries are used.

- **TMDB tags**: search TMDB's keywords, such as "thanksgiving".
- **Also include a genre**: every film of one TMDB genre. **Leave out films of these genres** drops unwanted
  ones, but never a film you picked by hand.
- **From your library**: Plex collections, only read and matched by title. Kometa collections that are
  missing out of season count as empty.
- **Picked by hand**: add titles one at a time.

#### Counts and verdicts

The editor counts the titles this row can draw on and shows one of three verdicts:

- **Too few films to fill this row (n of size)**: add a tag, collection or films. A row of films and shows
  fills each library separately, so either half can be short.
- **People's rows will be much alike**: a per-person row with fewer than 100 titles. Choose **Shared**.
- **Enough matches before row filters.**

Watched-title rules and a shared row's minimum watcher count can still make the row shorter.

#### When a season finds nothing

If a season finds nothing for one of the row's libraries (all watched, no tagged shows, or a missing Kometa
collection), that library's collection stays hidden with last season's films until a run finds some.

Moving a showing season's day by no more than its days before plus days after keeps it on screen. The next
run rebuilds it.

#### Editing and deleting

A built-in season can be renamed, but not deleted or given other dates or films. Deleting one of your own
unticks it in every row. If it is a row's only season, Shortlist refuses and names the rows: give them another
season, or delete them, first.

### Season names in your language

`{season}` in a row's name shows the season's name as the row editor lists it. To see every season in your
language, choose it under **Settings → Defaults → Language for row names**. In Danish, a row named
`{season_emoji} {season} · Udvalgt til dig` reads "🎄 Jul · Udvalgt til dig" from its next run. The seasons'
dates and films stay the same.

You can choose Danish, Dutch, French, German, Italian, Norwegian, Polish, Portuguese (Brazil), Spanish or
Swedish. Days with no common name in your language, such as Anzac Day, stay in English.

To use another name, or a language that isn't listed, open a Seasonal row and press **Rename** beside
Valentine's Day, Halloween or Christmas, or **Edit** beside one you added. A name you typed stays when you change
the language. To put a built-in one back, press **Use the original name** in the **Rename** window.

If Shortlist says a language can't be used yet, one of your own seasons or rows already has a name it needs. The
message says which. Rename that one, then choose the language again.

## Name it after the season

Put `{season}` and `{season_emoji}` in the row's name:

```text
{season_emoji} {season} picks
```

It shows as "🎃 Halloween picks" in October and "🎄 Christmas picks" in December. The other placeholders are
in [Naming a row](../rows.md#naming-a-row).

## What goes in it

A per-person row leads with the season's films closest to what each person watches: someone who watches
thrillers gets Die Hard before a Christmas romance. A shared row holds the season's films most people on your
server have watched. The template ignores release dates, because seasonal favourites are mostly old.

### Films only, by default

The template leaves TV out, because TMDB tags few shows. A row with TV keeps last season's TV collection
through any season with no shows.

## Between seasons

The row is hidden from every Plex screen but kept. The nightly run before a season opens builds it, and it
appears at midnight on the first day. It is hidden at midnight after the last. Set the row's schedule to
**Nightly**, or a new season can appear a few days late.

## What a seasonal row does differently

- AI web search and AI matches are skipped.
- People without enough watch history get the season's best-rated films on your server.

## How it reads TMDB

Season lists are read from TMDB once a run and cached for a week (a few hundred requests the first time).
If a list can't be read, the row keeps what it has and the run names it.
