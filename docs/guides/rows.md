---
title: "Rows and templates"
description: Start a row from a template, choose what kind of row it is, and name it. What fills each kind, seasonal rows and where a row sits on Plex each have their own page.
heading: Rows and templates
updated: 2026-10-10
---

A row is one Plex collection per person (or one shared by everyone, for Popular on this server),
rebuilt on its own schedule. This page covers starting a row and the choices every row makes. More
detail:

- [How a row is filled](rows/how-a-row-is-filled.md): Because you watched and Watch it again rows, people
  with too little history, and the order titles appear in.
- [Seasonal rows](rows/seasonal.md): rows that follow holidays, film days and your own dates.
- [Where a row shows](rows/placement.md): Home and the Recommended shelf, placement next to other
  collections, posters, descriptions and sort titles.
- [Your requests rows](requests.md#your-requests-rows) and per-row request settings are in the
  Requests guide.

## Starting from a template

**Rows → Add a row** opens a page where you pick a kind of row, choose a starting template if the kind
has more than one, name the row and choose who gets it. A preview shows what it will look like on
Plex. Press **Add row** to create it. Every field stays editable afterwards, and **Set every option
yourself** opens the full editor instead.

The twelve templates:

- _Picked for You_: titles they haven't seen, matched to what they like.
- _Because you watched…_: more like one recent watch.
- _Watch it again_: favourites they've finished.
- _Your requests_: titles someone requested that are now ready on Plex.
- _From your watchlist_: titles on someone's own Plex watchlist that are now in your library.
- _Fresh finds_: refreshes every night, nothing they've watched.
- _Seasonal_: a row that shows only around dates you pick.
- _From the vault_: built once and never re-picked on a schedule. Only watched titles are replaced, and
  it excludes watched titles even if the global setting allows some.
- _Popular on this server_: what many people here watch.
- _Movie night_: ten films per person, refreshed weekly.
- _More TV to watch_: series they have never opened.
- _Describe a row_: an [AI row](ai.md#an-ai-row), which needs an AI provider. Its button says **Continue** and takes you to the editor to write the list first.

<figure class="shot">
  <img src="{{ '/images/templates.webp' | relative_url }}" width="1440" height="1400" loading="lazy"
       alt="The Add a row page: the row kinds to pick from, starting templates, the name each person sees, and a preview of the row on Plex.">
  <figcaption><strong>Rows → Add a row</strong>: the kinds, the templates and the preview.</figcaption>
</figure>

Every template starts with **Everyone** as its audience: everyone with Shortlist enabled. In the
editor, **Per person / Shared** sits above **Row type**, and you can change the template's choice
before saving.

- **Shared:** Seasonal and Popular on this server. Seasonal starts with 15 films watched by at
  least two people; Popular starts with 20 titles watched by at least three.
- **Per person:** every other template. Their picks depend on each person's viewing or requests.

Because you watched uses one recent watch for recommendations and web searches. Source selection
and request limits follow your server settings. These starting defaults apply to new template rows. Saved rows keep
their settings.

## Editing a row

The editor opens with **Row scope**: **Per person** gives each person their
own picks; **Shared** gives everyone in the audience the same server-popular titles. The row types
offered follow that choice, and Seasonal is available in both.

The row editor is one page. A jump list on the side goes to each section: **Name & look**,
**Who gets it**, **What goes in**, **Schedule**, **Placement**, **Requests** and **Danger zone**.
The **Live on Plex** strip at the top holds the changes that apply to Plex immediately: the row's
on/off switch, **Rename on Plex** and **Run now**. Everything else stays a draft until you save. The
sticky save bar at the bottom lists what is about to change and has **Save changes** and **Discard**.
Removing or deleting a row is in the Danger zone, with a confirmation.

**Rated by · global setting** saves immediately and affects every row and Requests.

Under **Who gets it**, **Everyone** reaches everyone with Shortlist enabled and **Choose people**
lets you select recipients. **Search people** finds someone; **Show** sets the page size (10, 25, 50
or All). Selections stay selected across searches and pages and apply when you save the row.

## Row kinds

In the editor, choose **Per person** or **Shared**, then **Change row type**. Each kind fills the
row differently, and the settings below it change to match.

- **Picked for You**: titles they haven't seen, matched to everything they like.
- **Because you watched**: more like one thing they watched recently, named after it, like "Because
  you watched Dune".
- **Watch it again**: favourites they've already finished, ready to rewatch.
- **Your requests**: what they asked for, once it's on Plex. Each title leaves once
  they've watched it. See [Your requests rows](requests.md#your-requests-rows).
- **From your watchlist**: what's on their own Plex watchlist and is now in your library, in watchlist
  order. Each title leaves once they've watched it. It needs Overseerr connected (**Settings →
  Connections**) and rebuilds on every run. See [From your watchlist rows](requests.md#from-your-watchlist-rows).
- **Seasonal**: appears only around the holidays you pick, like Halloween or Christmas.
- **Popular on this server**: what many people here are watching. Everyone sees the same row.

Seasonal is a schedule on top of Picked for You, Because you watched, Watch it again or Popular on
this server. Pick it, choose the seasons, then choose **how it's filled**. The settings for that fill
show underneath as usual. In the editor, **Per person** offers the three personal fills under
**What goes in → How it's filled**; choose **Shared** above **Row type** to fill a seasonal row with
Popular on this server. Switching between these keeps the seasons and their timing. Your requests
and From your watchlist can't be seasonal. See [Seasonal rows](rows/seasonal.md).

The default row can't be Seasonal, and the picker shows it disabled with an explanation. If the
default row's name (**Settings → Defaults → Row defaults**) uses `{top_seed}`, it is a Because you
watched row and the other kinds are disabled, with a link to where the name is changed.

### Switching a row's kind

You can switch a saved row's kind at any time. A dialog ("Change this row to X?") lists what changes:
settings that appear or disappear, and anything the new kind forces (a row whose name follows a
watch picks new titles every night). Nothing applies until you confirm, and switching back restores
the original settings. On a new, unsaved row the switch applies at once. The **Per person / Shared**
choice uses the same confirmation. Saving applies the switch.

When a switch needs a new name, saving stores it with the switch. The rename screen renames the row
on Plex straight away. A name that uses `{top_seed}` appears the next time the row runs. A switch to
or from Popular on this server uses the new name when the row is rebuilt, and a switched-off row
takes it when you turn it back on and it runs. Until you save, the new name sits in the Name box.

The dialog also says what happens on Plex once you save:

- **Between a per-person kind and Popular on this server** changes Plex immediately. Switching a
  per-person row to Popular removes everyone's own copy right away, and the shared row is built the
  next time the row runs, if enough people have watched titles in common. Switching a shared row
  back removes the shared row right away, and each person gets their own row on the next run. Until
  then nobody has the row.
- **Switching to Seasonal** applies the season dates on Plex straight away. Outside the dates, the
  row is hidden as soon as you save.
- **Switching away from Seasonal** puts a row that is hidden between seasons back on Plex straight
  away, still holding the titles from its last season.
- **Every other switch** doesn't touch Plex until you save and the row next runs.
- **A switched-off row** isn't on Plex, so no switch changes anything there. Its settings apply when
  you turn it back on. If **Pause all people** is on (Settings → System → Run speed), anything that
  waits on a run waits until you resume, and the dialog says so.

Saving a switch to a per-person kind is refused if another per-person row already uses the same name
in a shared library.

## Naming a row

A row's name can be plain text ("Hidden Gems") or use a placeholder that fills in per person when
the row is built:

- `{library_name}`: the library the row is built in. `✨ {library_name} Picked for You` becomes
  "✨ Movies Picked for You" in your Movies library and "✨ TV Shows Picked for You" in your TV
  library. It is the default row name, so a server with several libraries gets distinct titles.
- `{user}`: the person's name. `{user}'s picks` becomes "Sarah's picks". That is their
  **nickname** if you've set one (Users → open someone → "Nickname (optional)"), otherwise the name
  Tautulli has for them, otherwise their Plex username. Changing a nickname renames their existing
  rows on Plex and leaves their privacy unaffected.
- `{top_seed}`: the title that most drove their recommendations. `Because you watched {top_seed}`
  becomes "Because you watched The Bear".
- `{season}` and `{season_emoji}`: on a [seasonal row](rows/seasonal.md) only, the season it's in and
  its emoji. `{season_emoji} {season} picks` becomes "🎃 Halloween picks" in October and "🎄 Christmas
  picks" in December. Shortlist refuses the save if a row that follows no season uses them.
- `{theme}` and `{theme_emoji}`: on an [AI row](ai.md#an-ai-row) only, the current theme's name and
  emoji. Shortlist refuses the save if any other row uses them.

Two rows can share a name only if they never build in the same library. A movies-only row and a TV-only
row can both be called "Picked for You". Plex would hold two rows with one name in one library as a
single collection, so Shortlist refuses the save and tells you which row has the name. A row set to
"every library of this type" counts as reaching libraries you add later, so pick specific libraries
to reuse a name.

For `{top_seed}`, the name uses the strongest pick that came from something the person watched. Picks
from trending, popular-on-your-server or web-search sources have no watch behind them, so they don't
set the name. If no pick has one, the name uses the watch the row was built from.

In a row covering Movies and TV, each library is named after its own watch: the Movies row after a
film, the TV row after a show. A library borrows the other's name only when the row has no watch of
its type. With two libraries of one type, such as TV Shows and Anime, each is named after a watch it
holds. See [A row in more than one library](rows/how-a-row-is-filled.md#a-row-in-more-than-one-library).

For what a `{top_seed}` row does for someone with too little watch history, see
[People without enough watch history](rows/how-a-row-is-filled.md#people-without-enough-watch-history). You
can rename any row at any time in the row editor. The collection on Plex is renamed in place, so it keeps its shelf position and privacy.

By default every row is built from a person's 30 most recent watches blended together, so a row
titled "Because you watched The Bear" means "because you watched these thirty things,
one of which was The Bear". To tie the name to one watch, narrow it under **Row editor → Because you
watched → Which watch it's based on → Based on**. See
[Because you watched rows](rows/how-a-row-is-filled.md#because-you-watched-rows) for the options and what
each means for the name.

**Settings → Defaults → Refresh & variety → Recent watches to match** sets how many recent
watches every discovery source searches from. A row can override it in its own kind settings (for
Picked for You, under **How picks are chosen**; for Watch it again, under **When their finished titles
run out**). The global setting stops at 5, and a row can go down to 1. **Recent watches for AI web
search** takes a slice off the front of that list and caps the AI web-search source alone, when it searches
with Exa, SearXNG or Keenable. With your AI provider's own search it has no effect. **History
for AI web search** adds long-time favourites and older watches to the recent
ones (Recent only, A little older, Balanced, Deep or Custom). It defaults to Recent only, and a row,
or one person on a row, can set their own.
