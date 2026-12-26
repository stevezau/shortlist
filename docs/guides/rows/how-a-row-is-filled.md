---
title: "How a row is filled"
description: How Because you watched and Watch it again rows choose their titles, what people with too little watch history get, and the orders a row's titles can appear in.
heading: How a row is filled
updated: 2026-12-26
redirect_from:
  - /guides/rows/what-goes-in/
---

Because you watched rows follow one recent watch. Watch it again rows start from what someone has
already finished.

<figure class="shot">
  <img src="{{ '/images/user-detail-crop.webp' | relative_url }}" width="1453" height="1025" loading="lazy"
       alt="Shortlist's page for one person, sarah: her Picked for You row with each pick's reason, such as Fight Club, because you watched drama like GoodFellas.">
  <figcaption><strong>Users → a person</strong> lists their picks with the reason behind each one.</figcaption>
</figure>

## Because you watched rows

Choose **Because you watched** as a row's kind, or start from the _Because you watched…_ template.
The row is named after one recent watch and filled with things like that title. **Which watch it's
based on** decides which watch (or watches) that is.

**Based on**, for a row covering both Movies and TV:

- **Their latest film and their latest show**: one watch of each. The row's name is about that one
  film or show.
- **Only the last thing they watched**: a single watch, film or show, whichever is more recent.
- **A blend of their last N watches** (3 or more): several recent watches blended into one set of
  suggestions. The row still names the strongest of them (see [Naming a row](../rows.md#naming-a-row)),
  but the further past 2 you go, the less that name describes what built the row. A blend can't take
  turns. A row whose name uses `{top_seed}` can leave N on **Use the global default** to follow
  Settings.

A row covering only Movies (or only TV) offers **Their latest film** (or show), a single watch, or
**A blend of their last N films** (2 or more).

**Only the last thing they watched** on a row covering both Movies and TV builds from only one library,
because a single watch is either a film or a show. The other library's collection never builds, and
the editor tells you so. Use **Their latest film and their latest show**, or split the row to Movies
only or TV only.

**Take turns between their last [N] watches** cycles which single watch the row follows. The row
works through the last N (up to 20), moving on by one each day and starting over at the end. It is
enabled while **Based on** is a single-watch option and disabled, with a note, for a blend of 3 or
more.

**Name for new people** sets the row's name for a person with too little watch history to have
a `{top_seed}`, such as "✨ Picked for You". See
[People without enough watch history](#people-without-enough-watch-history) for the rest of what that
setting controls.

A Because you watched row rebuilds every night when its name uses `{top_seed}` or when it takes turns
between more than one watch, so **Titles refresh every** isn't offered. A row with a plain name and
one watch at a time keeps **Titles refresh every**.

Rebuilding nightly means a Plex write most nights, per person and per library, because the row swaps
its weakest third for new titles even when the watch hasn't changed. An ordinary row on the default
pace writes about weekly. It adds no AI usage.

## Watch-it-again rows

Choose **Watch it again** as a row's kind, or start from the _Watch it again_ template. The row is
built from what each person has already **finished** in that library: films they watched, and series
with at least 80% of their episodes watched. New suggestions only fill the row when they haven't finished
enough titles.

What leads the row:

1. Titles they rated 4 stars or more in Plex, highest first (when Plex ratings are on).
2. Titles close to what they've been watching lately.
3. Whatever they've gone longest without seeing.

What stays out: anything they finished in the last **30 days** (change it with **Skip titles
finished in the last**, or set 0 to allow everything), titles they rated low (when Plex ratings are
on), and genres you excluded for them. Someone with too little history still gets their finished
titles first, with the server's top-rated titles filling any room left.

### When their finished titles run out

The rest of the row is filled the way a Picked for You row is. The row editor groups those settings
under **When their finished titles run out**: **Recent watches to match**, **Sources** and
**Recent releases**, plus **Take turns between their last [N] watches** while the watch count is 1 or
2. **Already-watched titles** and **Only series they haven't started** don't apply to this kind and
don't show. A fill-up title can still be requested if your library doesn't have it. See
[Different settings per row](../requests.md#different-settings-per-row).

## A row in more than one library

A row appears as one collection in each library it builds in, and each collection is built from that
library. With two libraries of one type, such as TV Shows and Anime, or Movies and 4K Movies, each is
built from the watches it holds and picks from its own suggestions. One library can't use up the
other's suggestions, and on a Because you watched row each is named after a watch it holds. A library
holding none of that person's watches is built from all their watches of its type. Two libraries of a
type the person has no watches in, such as Movies and 4K Movies for someone who only watches shows,
still pick from their own suggestions.

## People without enough watch history

Someone new to the server, or who barely watches, has too little history for Shortlist to recommend
from. **Settings → Defaults → Refresh & variety → Enough watch history** sets that line (10 watched
titles by default), and the setting beneath it decides what those people get:

| Choice                                     | What lands on their Plex                                                                                              |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| **Show top-rated titles**                  | They get the row, filled with what rates highest on this server. This is the default.                                  |
| **No row**                                 | No row is created, and any row they already have is **removed**.                                                       |

Those top-rated rows leave out what they have already watched, as their other rows do, and any genres
you excluded for them.

The row appears (or returns) on the night they reach the threshold.

If Plex or plex.tv does not answer on a night and what could be read is under that line, rows they already
have are left as they are and the run marks that person failed.

A `{top_seed}` row has no watch to name itself after for someone new. It is not built for them unless
you fill in **Name for new people**, and they get it once they have watched enough.

A row can override this in the row editor. A setting marked **server default** follows Settings. Press
**Override** to set the row's own, and **Reset** to follow Settings again.

The person still appears on the Users page, flagged as needing more watch history. The run's entry
for them says how many titles they have watched so far and what was skipped. Shared rows are
unaffected.

## The order titles appear in

**Row editor → What order the titles appear in** decides how a row's titles are arranged in Plex:

| Order               | What you get                                                                              |
| ------------------- | ----------------------------------------------------------------------------------------- |
| **Best match**      | Strongest suggestions first, by how well each title matches their viewing                 |
| **Highest rated**   | Highest score first, from whichever service you configured                    |
| **Newest released** | Most recently released first                                                              |
| **Shuffled**        | A different order every day, from the same titles                                            |
| **Just added**      | Whatever is new to the row goes to the front, the rest follow in match order              |
| **Taking turns**    | The front moves along by one title a day, so every pick gets a turn there                 |

**Newest released** is about when a film or show came out. **Just added** is about when it joined this
row.

**Highest rated** uses TMDB by default, which needs no setup. To sort on IMDb, Trakt, Rotten Tomatoes
or Metacritic, set **Settings → Defaults → Refresh & variety → Rate titles using**. Those ratings come
from MDBList and need its API key (the same one the Requests feature uses). Without a key, once
MDBList's daily quota is spent, or when MDBList can't be reached, the whole row falls back to TMDB.

**Shuffled** and **Taking turns** reorder the row on Plex every day, including days when nothing else
about the row changed. Each costs one Plex write per title out of place, per person, per night. On a
server with many people that is a lot of writes, so neither is on by default. The other four orders
add no writes.

Both are stable within a day: re-running a row the same night reproduces the same order, and two
people's copies of one row shuffle differently.

**Just added** only moves on the nights a row refreshes, because on other nights nothing has arrived.
If the front of a row feels stuck, lower **Titles refresh every**, or use **Taking turns**, which
moves the front every night.

### Who sorts this row

Set **Who sorts this row** to **Plex** to let Plex sort the row, which makes it faster to build, most of
all in large libraries. **Shortlist** is the default and can use any order above. Plex can only sort by
rating, release date or shuffle, so choosing **Plex** fades the other three orders. **Highest rated** then
uses Plex's audience rating (the one Plex shows) and ignores **Rated by**, and **Shuffled** reshuffles
whenever Plex rebuilds the row. Switching rebuilds the row once, so any Plex tool that keeps settings per
collection, such as Agregarr, loses them for this row.

## Length, year and rating limits

Picked for You, Because you watched and Watch it again rows can set three optional limits under
**What goes in**. Each is off while its box is blank. Your requests and the popular shared row don't
offer them.

- **Longest it can run (minutes)** (1 to 600) leaves out films longer than this. For a show it is the
  length of one episode.
- **Released between** takes a first year and a last year (1850 to 2200). Fill in one end or both. The
  first year can't be later than the last. A show's year is the year it first aired, so a long-running
  series that began before your cutoff counts by its start year.
- **Lowest rating (out of 10)** (0 to 10, decimals allowed) leaves out titles rated below this, using
  the TMDB rating. 0 is the same as no limit.

What to expect:

- A title whose release year, rating or length TMDB doesn't know is kept, and so is one TMDB failed to
  answer for. If TMDB fails five lookups in a row, Shortlist stops asking and keeps the rest of that
  row's titles unchecked.
- Once a lowest rating is set, titles nobody has rated are dropped, when TMDB has no votes for them. A
  title whose source gave no rating, such as one from Trakt, is looked up on TMDB first.
- The limits also apply to the "Popular on this server" titles a row falls back to for someone with
  little history. Request demand from a limited row follows its year and rating limits, but not its
  length limit.
- Changing a limit rebuilds the row on its next run. A limited row shares its AI web search with an
  identical row that has no limits, so a limit adds no AI cost.
- A tight limit can leave a row short. The run trace lists dropped titles as "outside this row's
  limits".

## AI instructions

When **AI web search** is one of a row's sources, the row editor shows an **AI instructions** field
under **What goes in**. It tells the AI what to look for, such as "prefer award-winning dramas from
the last ten years" or "no horror". You can also set a server-wide default in **Settings → Defaults →
Title sources**, inside the **AI web search** panel. It saves on its own. Left empty, Shortlist's built-in
guidance is used. **Write your own** there starts from Shortlist's wording, placeholders included, and
saving it unchanged keeps the built-in default, so no row rebuilds.

Each row picks one of three modes:

- **Use the default**: the row follows the server-wide text.
- **Add to the default**: the server-wide text, then yours after it.
- **Write your own**: your text replaces the default guidance. Shortlist's fixed parts, listed below,
  still apply.

The text can be up to 2000 characters. Three placeholders fill in when the AI is asked: `{count}` is
how many titles it is asked for, `{year}` is this year and `{last_year}` is last year. Any other brace
is sent as you typed it.

Shortlist always adds a few things you can't change: today's year, an instruction to search rather
than answer from memory, the exact title and release year for every pick, released titles only, and
the reply format. Every suggestion is still checked against your library, each person's watch history
and what they're allowed to see, so instructions can narrow a row but can't put a title in front of
someone who shouldn't see it.

What to expect:

- Only AI web search reads them. TMDB and Trakt sources on the same row don't.
- With Exa, searches start from each person's recent watches and are shared between people. The
  instructions decide which of Exa's titles the AI keeps, not what Exa searches for.
- With Claude, GPT or Gemini searching for themselves, the instructions steer the search too.
- With SearXNG or Keenable, they decide which titles the AI picks from the results.
- With no AI provider, or a provider that can't search for itself (such as a local model) and no Exa,
  SearXNG or Keenable chosen, they have no effect. Choose one in **Settings → Connections**. With Exa
  and no AI provider, Exa's titles are used as found.
- Changing them rebuilds the row on its next run, whether they are the row's own or the server-wide
  default.
- Rows with different instructions can't share one AI web search, so such a row may cost its own AI
  call per person each run.

Before saving you can open the preview in the editor to see what the AI will be sent.
