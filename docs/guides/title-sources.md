---
title: "Title sources, refresh and blocking"
description: Where candidate titles come from, how often a row changes, how to override any of it per row or per person, and how to stop one watch skewing someone's picks.
heading: Title sources, refresh and blocking
redirect_from:
  - /guides/picks/
---

## Recommendation sources

**Settings → Defaults → Title sources** sets where candidate titles come from. Every enabled source
feeds one pool. Shortlist keeps only titles in your library and ranks them.

- **TMDB similar titles**: titles TMDB says are similar to what each person watched. The baseline.
- **TMDB discover by taste**: popular, well-rated titles in the genres each person leans toward,
  derived from their watch history.
- **Trakt related titles**: uses Trakt's recommendation graph, which often surfaces "what to watch
  next" picks that TMDB's similar list misses. It needs a Trakt API key (Connections). Trakt charges
  for API keys (VIP), so skip this source if you don't have one.
- **AI web search**: finds current titles from the live web. The search backend is chosen in
  Settings → Connections → AI web search: your provider's own search, Exa, SearXNG or Keenable. See
  [AI and cost](ai.md).

If none of a row's sources is set up, the row is left as it is and the run says what is missing.

Each row also chooses **which libraries** it builds in, using the row editor's Libraries picker. A
row builds one Plex collection per library you tick. All are ticked by default, or point a row at one
library such as "4K Movies". See
[A row in more than one library](rows/how-a-row-is-filled.md#a-row-in-more-than-one-library).

### How often rows rebuild, already-watched, and cost

**Settings → Defaults → Refresh & variety** holds these settings. Each can be overridden per row.

- **Titles refresh every**: days between rebuilds. `1` is
  nightly, `7` weekly, `30` monthly and `0` never reshuffles. The default is `8`. A row that isn't due
  doesn't change, even if you run twice in a day. On a rebuild night about the weakest third of the
  picks rotates out.

- **Hold for inactive people** (under **More recommendation controls** in Settings): a number
  of days. `0`, the default, turns it off. When on, a row that is due to rebuild is left alone while
  its person hasn't watched anything since it was last built, which saves a Plex write per held row.
  Once the row is that many days old it rebuilds anyway. A hold doesn't reduce AI cost.

  Set it higher than the rebuild cadence, or it does nothing. A row is one cadence old on
  its next due night, which is when the hold releases. Settings and the row editor warn you when the
  two cancel. A row named after a watch (`{top_seed}`) rebuilds nightly whatever its cadence says, so
  any hold above one day works there. A row with cadence `0` never rebuilds, so a hold does nothing.

  A shared row, or a row that takes turns between watches, never holds, and the editor hides the
  control for both. Changing a setting that decides the row's titles (including blocking a watch)
  also ends a hold. To see a hold, open the run, pick the person, and read the row's line in
  **Delivered**.

- **Recent releases** (-1 to 1, default `0.5`): how much release date counts in ranking. `0` ignores
  age. Positive values favour newer titles. Negative values (**Older**, the slider's left half) favour
  older ones. It reorders titles your sources already found and never removes any. To rule eras out,
  set the row's **minimum year** and **maximum year**. For a show, age is its first-air year. At `1.0`
  a title's weight halves about every 8 years of age, and at `0.5` about every 16. The slider shows
  what each era is worth before you save. If AI web search uses your AI provider's own search, it is
  also asked for newer titles above `0`, titles from any year at `0`, and older titles below `0`.

- **Already-watched titles**: the most of a row that may be titles the person has already finished. At
  0%, the default, finished titles and shows they have started are both left out. Above 0%, finished titles are
  listed after the unwatched ones, unless the row has another order.
- **Recent watches for AI web search**: how many of each person's recent titles the AI web-search
  source looks up, newest first, one cached search each. It applies to Exa, SearXNG and Keenable, where it is the main cost lever. It has no effect with your AI provider's own search.
- **History for AI web search**: recent watches are always included. The presets
  add long-time favourites (films watched twice or more, shows finished or with 20+ episodes watched,
  anything rated 4 stars or more) and older watches from across the years. Recent only is the
  default. With the AI's own search the extra titles are added to what the AI is told. With Exa,
  SearXNG or Keenable each one is one more search. **Older watches from** limits how far back the older ones
  reach. On a person's page, **Show this week's mix** lists the titles a row is using, and **Block
  title** keeps one out of their picks from then on.

### If a watched title still gets recommended

Run **Activity → Jobs → Sync watch history**. It re-reads every person's watched set, writes nothing
to Plex, and updates the "N titles watched" count on the Users page. Any run after that leaves the
title out. The usual cause is timing: a title marked watched after the last run stays eligible until
the next one. See [Troubleshooting](troubleshooting.md) for other causes.

### Any row can override all of this

Settings → Defaults → Refresh & variety sets what a row uses unless the row says otherwise. Open any
row (Rows → Edit) to override:

| In the row editor                                    | What it overrides                                                                         |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| **Recommendation sources**                           | Switch to "Choose for this row" and tick its own sources                                  |
| **Libraries**                                        | Which Plex libraries it builds in, which also sets what it recommends                     |
| **Titles refresh every**, **Already-watched titles** | How often it refreshes, and how much already-watched it allows                            |
| **Hold for inactive people**                         | How long it waits when its owner has watched nothing since it was built                   |
| **Recent releases**                                  | How much release date counts for this row                                                |
| **How many titles**, **Audience**                    | How many titles, and who gets it                                                          |
| **Recent watches for AI web search**                 | How many recent watches AI web search looks up for this row (shown only on rows using it) |
| **History for AI web search**                        | How many long-time favourites and older watches AI web search adds (shown only on rows using it) |
| **Request tag (optional)**                           | The Radarr or Sonarr tag on titles requested for this row's audience                      |

A setting marked **server default** (for sources, **Use global default**) follows Settings. The Rows list shows each row's overrides on its
card.

How many titles and recent-watches depth can also be set for a single person on a single row. Open that
person (Users → click them), find the row, and use **Customize for this person**. Their value wins
over the row's, which wins over the global default.

The default Picked for You row takes its name and size from Settings → Defaults → Row defaults. The
row editor points you there.

Some changes clean up Plex right away, without waiting for a run:

- **Delete a row**: its collections are removed from Plex immediately, for everyone who had it. The
  titles stay in your library.
- **Rename a row**: its collection is retitled in place for every person.
- **Disable a user, or drop someone from a row's audience**: that person's collections are removed
  immediately.
- **Remove from Plex** (under **Remove or delete** on a row): clears a row's collections without
  deleting the row's settings.
- **Disable a row** (its on/off switch): its collections are removed from Plex right away. The row's
  settings are kept.

## Blocking a watch

When one of a person's recent watches isn't really them, such as a film they put on for someone else
or a genre they don't want more of, block it. The watch stays in their history and stops shaping their
picks.

The natural place is a run's **How we picked** page, on the list of watches the row searched from.
There is also a search box on a person's detail page (**Users → someone → Settings → Blocked titles**)
for a title you remember but can't find a run for.

Blocks are per person. A shared row has its own server-wide block list.

## Letting people block their own

**Respect Plex ratings** (Settings → Defaults → Refresh & variety): when someone rates a title 1 star
or gives it a thumbs-down in Plex, it stops being used to find similar things for them, as if you had
blocked it. They rate titles in Plex as usual.

- Only a low rating acts.
- Ratings land on the next sync, however old the title.
- A rating only matters for a title a row would search from. Rows are built from someone's most
  recent watches, so disliking a film from two years ago is recorded and changes nothing.
- Shared rows ignore ratings, as they ignore blocks.
- Ratings written by another tool are ignored. If you run Kometa's rating sync, or anything else that
  copies IMDb scores into Plex's user rating, Shortlist doesn't read those as the person's opinion:
  Plex's own star control writes whole numbers only, so a rating with a decimal wasn't typed by a
  person. A person's page says so when this is happening to their account.

**Users → someone → Watched** shows what they rated each title and which ones are now left out.

In a run, open **How we picked** for a person. The "Watched recently" step says in one line what
ratings did on that run (off, on but nothing rated low enough, on but the account's ratings were
ignored as tool-written, or how many titles a rating dropped) and lists the dropped ones. That line
reports the setting as it was when the run happened.
