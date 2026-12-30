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

**Row editor → Placement → Edit placement → Where it shows** has four independent switches:

|                       | Just me | Everyone else |
| --------------------- | ------- | ------------- |
| **Recommended shelf** | ☑       | ☑             |
| **Home screen**       | ☑       | ☑             |

**Just me** is your own row. **Everyone else** is the people you share with and Plex Home members, who each
see only their own row. A shared row has one Recommended shelf switch, which applies to everyone.

With all four off, the row is still built and private, in the library's **Collections** tab.

Share filters can't hide anything from you, the owner. So with **Everyone else → Recommended shelf** on,
every friend's row is on your shelf too. Turn it off and leave **Everyone else → Home screen** on: each
friend still gets their row on their own Home.

## Show a row only on some days

**Row editor → Placement → Show this row → Only on these days** limits a row to the days you tick. On other
days it is hidden but keeps its titles. Two rows can take turns: one on Mon/Wed/Fri and one on the rest.

The Rows page marks such a row **Hidden today** on the days it is off. A row can also be missing because it is
switched off, the person is paused, or they have too little watch history and **Fallback for new people** is
**No row**.

Changes take effect immediately, and days turn over at midnight on the server's clock. Some Plex apps cache
the Home screen: on a Shield, leave it and come back.

## Row placement (Recommended shelf)

Plex adds new collections at the **end** of a library's _Recommended_ shelf, so if another tool (like
**Kometa**) manages collections there, Shortlist's rows can end up at the bottom.

Set each row's spot, per library, in **Row editor → Placement → Position in the Recommended shelf**:

- **Top of the shelf** (default).
- **Right after…** / **Right before…** a collection. It must be showing on a shelf: one switched off in
  Plex's _Manage Recommendations_ can't be used.
- **Right after…** / **Right before…** another Shortlist row. That row needs a position in this library too,
  or this row goes to the top.
- **Don't place this row**: it stays wherever Plex put it, which for a new row is the bottom.

To stop Shortlist ordering the shelf at all, turn off **Settings → Defaults → Row placement → Let Shortlist
order the Recommended shelf**.

Shortlist applies your choice at the end of every run and in the nightly **Check and fix rows on Plex** job.

### Other tools' rows on the shelf

When Shortlist arranges a shelf it repositions every row on it, including other tools' rows. Their order
relative to each other is kept, and no collection is edited, renamed or promoted.

### If you also run Agregarr

Agregarr re-applies its own order roughly every 30 minutes, so its layout is what you see most of the day.
Either stop it ordering Shortlist's rows (or stop its "Randomize Home Order" job), or turn off **Let
Shortlist order the Recommended shelf**. Your rows stay private either way.

To exclude them, put `shortlist` in **Settings → General → Exclude from Ordering (Plex Label)** in Agregarr.
That covers every Shortlist row, including new people's. The field is in the maintained fork below, not in
Agregarr v2.9.1. When something keeps reordering your shelf, Shortlist raises an alert: see
[Troubleshooting](../troubleshooting.md#rows-keep-drifting-to-the-bottom-of-the-recommended-shelf).

#### Which Agregarr to run

Use the maintained fork at [bitr8/agregarr-dev](https://github.com/bitr8/agregarr-dev) (Docker image
`bitr8/agregarr`), a drop-in swap with the same config and database. The original `agregarr/agregarr` is no
longer actively released, and when it reorders a shelf it puts every collection on the **server owner's
Home**, where no share filter can hide a row. Shortlist clears that on every run, so rows can show there
between runs.

## Row posters

Pick one under **Row editor → Name & look → Poster**:

- **Plex default**: Plex's own artwork. Switching back to it restores that artwork when you save.
- **Upload**: your image (2:3 looks best, up to 8 MB), applied on the next run.
- **Text**: your **Title** and **Subtitle** over a gradient, no AI needed. `{user}`, `{library_name}` and
  `{top_seed}` work. **Art style** only changes the colours. The font covers Latin, Greek and Cyrillic. A title
  it can't draw, such as Chinese, Japanese or Arabic, gets no poster and the row keeps the picture it has. A
  subtitle or a `{top_seed}` title it can't draw is left out, and so are emoji. When the title is the row's own
  name, renaming the row changes it too.
- **AI image**: made by your AI provider's image model from your text and **Art style**, both sent to the
  provider. Needs **OpenAI** or **Gemini**. When the text uses `{user}`, `{top_seed}` or a person's theme,
  only the art style is sent and Shortlist adds the words.

A row starts on **Plex default**. Rows made by [Choose your rows](../rows.md#choose-your-rows) start on
**Text** unless you pick **Plex’s own** there.

**Preview** shows a sample. A poster that can't be made never stops a row building. Old generated posters are
[cleared out](../interface.md#how-long-history-is-kept); uploads are kept.

## Description and sort order

Two optional fields in the **Row editor**:

- **Description**, under **Name & look**: the summary Plex shows on the row. `{user}`, `{library_name}` and
  `{top_seed}` work, and a `{top_seed}` description is empty for someone with nothing watched.
- **Sort title prefix**, under **Placement**: text put before the row's name in its sort title, such as
  `!010_`. It orders the library's **Collections** tab (`!` sorts before letters), not Home or the
  Recommended shelf. For those see [Row placement](#row-placement-recommended-shelf).

Changes reach Plex the next time the row runs and replace what the field held, including another tool's value.
Clearing a field hands it back to Plex, unless someone has changed it since. A value from before Shortlist set
the field doesn't come back.

Set each field in one tool only, or they overwrite each other on every sync. Leave them unset for Shortlist's
rows in Agregarr and Kometa, or add `shortlist` to Agregarr's excluded labels.
