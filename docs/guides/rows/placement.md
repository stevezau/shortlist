---
title: "Where a row shows"
description: Which Plex screens a row appears on, where it sits on the Recommended shelf next to other collections, and its poster, description and sort title.
heading: Where a row shows
updated: 2026-12-26
---

Each row sets where it shows: the Home screen, the library's Recommended shelf, both, or neither.

<figure class="shot">
  <img src="{{ '/images/plex-picked-for-you.jpg' | relative_url }}" width="1387" height="422" loading="lazy"
       alt="A Movies Picked for You row on a Plex home screen, filled with film posters">
  <figcaption>A row on the Home screen. Only the person it was built for sees it there.</figcaption>
</figure>

## Where a row shows

**Row editor → Where it shows** picks which Plex screens a row appears on. Each of the four switches
is independent:

|                       | You | Everyone else |
| --------------------- | --- | ------------- |
| **Recommended shelf** | ☑   | ☑             |
| **Home screen**       | ☑   | ☑             |

Every person gets their own Plex collection, so each switch applies to a different collection.
**You** is your own row, and Plex's Home shelf applies to the server owner alone. **Everyone else**
covers the people you've shared with plus Plex Home members, whom Plex groups together under Shared
Users' Home. Each of them sees only their own row, because every other row is excluded from their share
filter.

Turn all four off and the row is still built and kept private. It claims no Recommended slot, and
you'll find it under the library's **Collections** tab.

One limit: you can't hide friends' rows from _your_ Recommended shelf while leaving them on theirs.
Share filters hide a row from someone, and you own the server, so there is no share with yourself to
attach one to. With **Everyone else → Recommended shelf** on, every friend's row is on your shelf too.
Turn it off (leaving **Everyone else → Home screen** on) and each friend still gets their row on their
own Home.

A common setup: **You** both on, **Everyone else** Home only. You get your row on your Home and your
shelf, everyone else gets theirs on their Home.

## Show a row only on some days

**Row editor → Placement → Show this row → Only on these days** limits a row to the days you tick. On
the other days the row is hidden, not deleted. It keeps its titles and comes back on its next day
without being rebuilt. Two rows can share a week: set one to Mon/Wed/Fri and another to the remaining
days, and the Home screen alternates.

A row with days carries a **Hidden today** or **Showing today** badge on the Rows page. If a row is
missing and you didn't expect it, check that badge first. The other reasons are that the row is
switched off, the person is paused, or they have too little watch history and the row's cold-start
setting is **skip**.

- Days turn over at midnight on the server's clock. Someone watching from another timezone sees the
  change at your midnight.
- Some Plex apps cache the Home screen. A Roku re-reads it by itself. On a Shield, leave the Home
  screen and come back.

Changing the days takes effect immediately, with no wait for midnight or the nightly run.

## Row placement (Recommended shelf)

Plex adds new collections at the **end** of a library's _Recommended_ shelf, so if another tool (like
**Kometa**) manages collections on the same server, Shortlist's rows can end up at the bottom.

Each row chooses its own spot, per library, in **Row editor → Placement → Position in the Recommended
shelf**:

- **Top of the shelf**: the default, and the one position that always works.
- **Right after / before a collection**: pick an existing collection and sit the row next to it. It
  must be showing on one of that library's shelves. A collection switched off in Plex's _Manage
  Recommendations_ has no position to sit beside, and Shortlist tells you so.
- **Right after / before another Shortlist row**, so "Because you watched" can follow "Picked for
  You" wherever that ends up, including when that row is itself anchored to a collection. The other
  row needs its own position switched on in that library too. If it isn't, this row goes to the top
  instead, in your Rows order.
- **Don't place this row**: Shortlist never positions it, so it stays wherever Plex put it. A new row
  that nothing places starts at the bottom.

**Settings → Defaults → Row placement** holds one switch, **Let Shortlist order the Recommended
shelf**. Turn it off and Shortlist leaves the order alone.

Shortlist re-applies your choice at the end of every run and in the **Check and fix rows on Plex** job,
which runs nightly. It writes nothing if the shelf is already right.

### Other tools' rows on the shelf

Plex gives each shelf row a decimal position, and repeated inserts between two rows eventually run out
of precision. After that Plex accepts every move and applies none, for every client. To avoid this,
Shortlist arranges the shelf from the bottom up, which repositions every row on it, including other
tools' rows. Their order relative to each other is preserved, and only positions change: no
collection is edited, renamed or promoted. Rows that are on no shelf are left alone.

### If you also run Agregarr

Agregarr arranges the same shelf and re-applies its own order roughly every 30 minutes. Shortlist
applies yours once, at the end of the nightly run, so Agregarr's layout is what you see during the
day. To settle it, either exclude Shortlist's rows in Agregarr (or stop its "Randomize Home Order"
job), or turn off **Let Shortlist order the Recommended shelf**. Your rows are still built and kept
private either way.

In Agregarr, put `shortlist` in **Settings → General → Exclude from Ordering (Plex Label)**. That one
word covers every Shortlist row, including people who join later. The field exists in the maintained
fork below (`bitr8/agregarr:develop`) but not in Agregarr v2.9.1. When something keeps reordering your
shelf, Shortlist raises an alert; see
[Troubleshooting](../troubleshooting.md#rows-keep-drifting-to-the-bottom-of-the-recommended-shelf).

#### Which Agregarr to run

Use the maintained fork at [bitr8/agregarr-dev](https://github.com/bitr8/agregarr-dev) (Docker image
`bitr8/agregarr`). The original at `agregarr/agregarr` is no longer actively released, and when it
reorders a shelf it re-promotes every collection onto the **server owner's Home**, the one place no
share filter can hide a row. Shortlist clears that flag on every run, so rows can be visible there
between your runs. The fork is a drop-in swap with the same config and database. It still reorders
the shelf, so the options above still apply.

## Row posters

Each row can have its own artwork on Plex. Under **Row editor → Name & look → Poster**, pick one of:

- **Plex default**: leave Plex's own collection artwork alone (the default). Switching a row back to
  this after it had a custom poster reverts the artwork on Plex on save.
- **Upload**: your own image (a tall 2:3 poster looks best; up to 8 MB). It is downscaled and stored,
  then applied to the row's collections on the next run.
- **Text**: your **Title** and **Subtitle** over a gradient. It needs no AI. Use `{user}`,
  `{library_name}` and `{top_seed}` to personalise the text. **Art style** only changes a Text
  poster's colours. The text is drawn in Noto Sans, which has Latin, Greek and Cyrillic letters.
  Chinese, Japanese, Korean, Arabic and Hebrew letters and emoji show as boxes.
- **AI image**: an image generated from your text and **Art style**, using your AI provider's image
  model. It is available when that provider is **OpenAI** or **Google**. Anthropic and local servers
  can't generate images, so use a Text poster or Upload there. The text and art style are sent to the
  provider. When the text uses `{user}`, `{top_seed}` or a person's own theme, only the art style is
  sent: the AI draws the artwork and Shortlist adds your words itself, in the font a Text poster uses.

**Preview** shows a sample before saving. Generated images are made once and reused across runs, and
refresh when you change the text or style. The nightly clear-out deletes a Text poster unused for 30
days and an AI image unused for 400. Your uploads are never deleted. A poster that can't be made never
blocks a row from
building.

## Description and sort order

Each row can also set two fields of its Plex collection in the **Row editor**:

- **Description**, under **Name & look**: the summary Plex shows when someone opens the row. It fills
  in `{user}`, `{library_name}` and `{top_seed}` the way the row's name does. A `{top_seed}`
  description for someone with nothing watched is left empty. The **On Plex** card beside it shows the
  name, description and poster for a sample person.
- **Sort title prefix**, under **Placement**: text put in front of the row's name to make its Plex
  sort title, such as `!010_`. It decides where the row sorts in the library's **Collections** tab
  (`!` sorts before letters). It doesn't move the row on Home or the Recommended shelf; that is
  [Row placement](#row-placement-recommended-shelf). The prefix goes in front of the row's current
  name, so a renamed row, or one named after `{top_seed}`, keeps sorting under it.

Both are empty by default, and empty means Shortlist leaves that field on Plex alone. Changes reach
Plex the next time the row runs and replace whatever that field held, including a value another tool
set. Clearing a field hands it back to Plex (no description, and a sort title Plex builds from the
row's name), but only where Plex still holds the value Shortlist wrote. If someone changed it since,
it is left alone. A value another tool held before Shortlist set the field doesn't come back.

Set each field in one tool only. Agregarr and Kometa can set a collection's summary and sort title
too, and two tools setting the same field overwrite each other on every sync. Leave them unset for
Shortlist's rows in the other tool. Agregarr can skip Shortlist's rows entirely if you add the
`shortlist` label to its excluded labels.
