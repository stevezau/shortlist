---
title: "Seasonal rows"
description: "A seasonal row follows the calendar: Halloween films and horror in October, Christmas films in December, romance before Valentine's Day. Between seasons it is hidden from every Plex screen, and it comes back by itself when its next season opens."
heading: Seasonal rows
updated: 2026-10-05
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

Start from the _Seasonal_ template, or choose **Seasonal** as a row's kind in the row editor.

Seasonal adds a schedule to another row kind (see [Row kinds](../rows.md#row-kinds)). Picking it
ticks every season to start, then shows **How it's filled**: Picked for You, Because you watched,
Watch it again or Popular on this server. That kind's own settings show underneath.

The template starts as **Shared** for **Everyone**, with 15 films watched by at least two people. It
follows the three built-in seasons and rebuilds nightly. With too little overlapping viewing, the row
can be short or empty. Choose **Per person** for individual recommendations. Making an existing row
seasonal keeps its current sharing choice.

Choose **Per person** or **Shared** above **Row type** in the row editor. **Per person** offers Picked
for You, Because you watched and Watch it again under **How it's filled**. **Shared** uses the
season's most-watched titles for everyone in the audience. Switching between them keeps the selected
seasons and their timing.

## The seasons

Three seasons are built in. You can add ready-made seasons (holidays, film days and monthly
spotlights) or create your own. Tick the ones this row follows. Each row ticks its own, so one
seasonal row can follow Halloween and another Christmas.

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

**Built-in seasons show from N days before and stay N days after** (0-90 days before, default 30;
0-30 days after, default 0) set each built-in season's window. They give the dates in the table
above. When windows overlap, the season coming up next wins. Weekdays under **Placement** narrow a
season further. Your own seasons carry their own timing.

### Your own seasons and ready-made choices

The year strip under the season list draws every ticked season's window and says where two overlap.

#### Adding a ready-made season

Open **Add more seasons**. Search by name or description, or browse
**Holidays**, **Film days** and **Spotlights**. Each choice explains its theme and dates, counts matches
in this row's libraries, and shows up to three matching titles when available.

Press **Add** to save the season with its supplied dates and sources and tick it in the row you are
editing. **Save the row** to keep that selection. The season is available to every Seasonal row on
the server as soon as it is added. Use **Customise** to open the editor first if you want to rename it,
change its dates or adjust its sources. A film-only choice can't be added directly to a TV-only row;
use **Customise** to add sources that reach shows.

Regional holidays show their region. Season names must be unique, so use **Customise** to rename one
if you add both regional versions. A season name is also refused if a row named after its season
(`{season} picks`) would get a title that another row already has in a library they share, because
the two rows would be one collection on Plex.

#### Making your own

Press **Create your own**. Give it a name and an emoji, then choose when it is:

- a fixed day, such as 17 March
- the nth or last weekday of a month, such as the 4th Thursday of November
- a day counted from Easter, up to 63 days either side
- a **Full month**, from its first day through its last, including 29 February in leap years

29 February is refused as a fixed day, because the season would skip three years in four. Under
**Shows from N days before / stays N days after** (default 7 before, 0 after) set its window. The
editor shows the next date and the window it gives. Full-month seasons have no days-before or
days-after controls: their window is the selected calendar month.

#### Where its films come from

A season takes films from four sources, combined. Add at least one:

- **TMDB tags**: search TMDB's keywords (for example "thanksgiving") and add as many as you like.
- **Also include a genre**: include every film of one TMDB genre. Use **Leave out films of these
  genres** to drop genres you don't want (Horror from a St Patrick's Day season, say). Leave-out
  never drops a film you picked by hand.
- **From your library**: pick Plex collections on your server. They are only read, never changed, and
  are matched by title. Kometa collections that are missing out of season count as empty.
- **Picked by hand**: search your libraries and add titles one at a time.

Only films that are in your libraries are used, whatever the source.

#### Counts and verdicts

As you change sources, the editor counts the titles of the row's type (films
for a films row, shows for a shows row, titles for both) that the row can draw from in its libraries,
and compares that with the row's size. A season shows one of three verdicts:

- **Too few films to fill this row (n of size)**: add a tag, a collection or a few films. A row of
  films and shows fills each library from its own type, so it is short when either half is: **Too few
  shows to fill this row's TV library (0 of 15)**.
- **People's rows will be much alike**: a per-person row has fewer than 100 films to draw from, so
  everyone's row would be nearly the same. Switch to **Shared** in the row editor, which uses the
  season's most-watched titles. This never shows for a shared row.
- **Enough matches before row filters.**

These counts are source matches, before the row's other filters. A shared row's minimum watcher count
and watched-title rules can still make the delivered row shorter.

#### When a season finds nothing

A season can find nothing for a row in one of its libraries: a thin
season everyone has already watched, a TV library no tag reaches, or a Kometa collection that doesn't
exist yet. The row builds nothing there, and that library's collection keeps the previous season's
films, hidden until a run builds the new season into it. It is never deleted.

Moving a showing season's day by no more than its days before plus days after keeps its row on
screen. The row is rebuilt for the new day at the next run.

#### Editing and deleting

Built-in seasons can't be edited or deleted. Deleting one of your own
seasons unticks it in every row that follows it. If it is a row's only season, Shortlist refuses and
names the rows: give them another season, or delete them, first.

## Name it after the season

On a seasonal row, `{season}` and `{season_emoji}` fill in the season it is in. Paste this into the
row's name:

```text
{season_emoji} {season} picks
```

It shows as "🎃 Halloween picks" in October and "🎄 Christmas picks" in December. Shortlist refuses
the save if a row that follows no season uses either placeholder. The other placeholders are in
[Naming a row](../rows.md#naming-a-row).

## What goes in it

For a per-person row, the season's films on your server are ranked for each person. Films close to
what they watch lead the row, and the rest are weighed by how well their genres fit that person's
viewing. Someone who watches thrillers gets Die Hard before a Christmas romance.

With nightly refresh, a per-person row keeps the strongest two-thirds and replaces its weakest picks.
The template ignores release dates, because seasonal favourites are mostly old.

A shared seasonal row is the season's films that the most people on your server have watched, with
the same watched-by-at-least floor as any shared row.

### Films only, by default

TMDB tags few shows for a season. A seasonal row that also covers TV keeps last season's TV collection
up through any season with nothing to put in it, so the template leaves TV out.

## Between seasons

The row is taken off every Plex screen but kept, so it comes straight back. On the night before a
season opens, the nightly run builds the row for that season while it is still hidden, and it appears
at midnight on the season's first day. Leaving a season hides it at midnight too.

A row whose schedule isn't nightly can't do this on time, and the editor says so.

## What a seasonal row does differently

- AI web search is skipped. It searches from what someone watched, so almost everything it proposed
  for a season would be thrown away after you'd paid for it.
- People without enough watch history get the season's best-rated films on your server instead of the
  server's overall top-rated titles.
- The default row can't follow seasons. Add a seasonal row beside it instead.

## How it reads TMDB

Shortlist reads each season's list from TMDB once a run (a few hundred requests the first time, then
cached for a week), and only while a seasonal row is in, or about to start, its season. On a night the
list can't be read, the row keeps what it has and the run names it.
