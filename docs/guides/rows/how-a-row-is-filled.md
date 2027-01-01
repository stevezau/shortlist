---
title: "How a row is filled"
description: How Because you watched and Watch it again rows choose their titles, what people with little watch history get, and a row's title order, limits and AI instructions.
heading: How a row is filled
updated: 2027-01-01
redirect_from:
  - /guides/rows/what-goes-in/
---

How a row picks and orders its titles. For where the titles come from, see
[Where picks come from](../title-sources.md).

<figure class="shot">
  <img src="{{ '/images/user-detail-crop.webp' | relative_url }}" width="1453" height="1025" loading="lazy"
       alt="Shortlist's page for one person, sarah: her Picked for You row with each pick's reason, such as Fight Club, because you watched drama like GoodFellas.">
  <figcaption><strong>Users → a person</strong> lists their picks with the reason behind each one.</figcaption>
</figure>

## Because you watched rows

Choose **Because you watched** as a row's kind, or start from the _Because you watched…_ template. The row
is named after a recent watch and filled with titles like it. When those run out, your other
[sources](../title-sources.md), such as the genres they watch a lot, fill the rest. **Based on** decides which watch.

For a row covering Movies and TV:

- **Their latest film and their latest show**: one watch of each.
- **Only the last thing they watched**: a single film or show. Only that library's collection builds, so use
  the option above, or make the row Movies only or TV only.
- **A blend of their last N watches** (3 or more): the row is named after the strongest of them, so the more
  you blend, the less the name describes the row. A blend of 3 or more can't take turns, needs `{top_seed}`
  in the name, and can follow **Use the global default**.

A row covering only Movies or only TV offers **Their latest film** (or show), or **A blend of their last N
films** (2 or more).

**Take turns between their last [N] watches** (up to 20) moves the row to the next watch each day. It works
with a single watch or a blend of 2.

**Name for new people** names the row for someone with too little history to have a `{top_seed}`. See
[People without enough watch history](#people-without-enough-watch-history).

A row named with `{top_seed}`, or taking turns, rebuilds every night, so **Titles refresh every** isn't
offered. That means a Plex write most nights, per person and per library, against about one a week for an
ordinary row. It adds no AI usage.

## Watch-it-again rows

Choose **Watch it again** as a row's kind, or start from the _Watch it again_ template. The row is built
from what each person has **finished** in that library: films they watched, and series with at least 80% of
their episodes watched. It leads with:

1. Titles they rated 4 stars or more in Plex, highest first (when Plex ratings are on).
2. Titles close to what they've been watching lately.
3. Whatever they've gone longest without seeing.

It leaves out anything finished in the last **30 days** (**Skip titles finished in the last**, 0 allows
everything), titles they rated low (when Plex ratings are on) and genres you excluded for them.

### When their finished titles run out

The rest of the row is filled with new titles, as a Picked for You row would be. Set how under **When their
finished titles run out**. Those new titles can still be requested if your library doesn't have them: see
[Different settings per row](../requests.md#different-settings-per-row).

## A row in more than one library

A row makes one collection in each library it builds in, from that library's titles. With two libraries of
one type, such as Movies and 4K Movies, each is built from the watches it holds, with its own suggestions.
A library holding none of a person's watches uses all their watches of its type.

## Keeping out another row's titles

Tick rows under **Keep out titles already in** in a row's editor, and this row picks other titles. If that
would leave it short, some are let back in to fill it. When the other row later picks a title this one has,
this row swaps it on its next run, if it has a new title to put there. AI rows, and rows set never to refresh, keep it.

It doesn't apply to the top-rated titles a new person gets. **Watch it again**, **Your requests**, **From your
watchlist**, **Titles to ask for** and shared rows don't offer it.

## People without enough watch history

**Settings → Defaults → Refresh & variety → More recommendation controls → Enough watch history** (10
watched titles by default) sets how much someone must watch before Shortlist recommends from their taste.
**Fallback for new people**, below it, decides what they get until then:

| Choice                    | What lands on their Plex                                        |
| ------------------------- | --------------------------------------------------------------- |
| **Show top-rated titles** | The row, filled with what rates highest on this server (default) |
| **No row**                | No row, and any row they already have is **removed**            |

Top-rated rows still leave out what they have watched and genres you excluded for them. A Watch it again row
still leads with what they have finished. A `{top_seed}` row isn't built for them unless you fill in **Name
for new people**.

A row can override the fallback in the row editor. Shared rows are unaffected. If Plex or plex.tv can't be
read one night, their rows are left as they are and the run marks that person failed. Users and the run page
show who needs more history.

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

On an [AI row with a new list on a schedule](../ai.md#ai-rows-with-a-new-list-on-a-schedule) these settings are
under **Rules for every list**, and **Best match** is called **The AI’s order**.

**Highest rated** uses TMDB by default. For IMDb, Trakt, Rotten Tomatoes or Metacritic, set **Rated by** in
the row editor (it applies to every row). Those come from MDBList and need its API key. Without one, or when
MDBList is out of quota or unreachable, the row is sorted by TMDB.

**Shuffled** and **Taking turns** reorder the row every day, costing one Plex write per title out of place,
per person, per night. On a server with many people that is a lot of writes. The other orders add none.

**Just added** only moves on nights a row refreshes. If the front feels stuck, lower **Titles refresh
every**, or use **Taking turns**.

### Who sorts this row

Set **Who sorts this row** to **Plex** to make the row faster to build, most of all in large libraries.
**Shortlist** (default) can use any order. **Plex** can only sort by rating, release date or shuffle:
**Highest rated** then uses the rating Plex shows and ignores **Rated by**, and **Shuffled** reshuffles
whenever Plex rebuilds the row. Switching rebuilds the row once, so a tool that keeps settings per
collection, such as Agregarr, loses them for this row.

A row Plex sorts can also turn on **Hide titles each person has watched**. Plex then leaves a film out of
their row once they've watched it, and a series once they've watched every episode. **Watch it again** and
**Titles to ask for** rows don't offer it.

A **From your watchlist** row has one order of its own, so you can choose another only when Plex sorts it. Plex
can only shuffle a **Titles to ask for** row. A **Your requests** row is always sorted by Shortlist.

## How far back a Popular row looks

**Count what people watched in** sets which watches a **Popular on this server** row counts: the last **30
days**, the last **90 days**, or **All time**. A new row from the gallery starts at 30 days. A watch Plex has
no date for counts only under **All time**.

## Length, year and rating limits

Picked for You, Because you watched and Watch it again rows can set three optional limits under **What goes
in**. A blank box is off. A **Titles to ask for** row can set the last two.

- **Longest it can run (minutes)** (1 to 600): leaves out longer films. For a show it is one episode.
- **Released between** (1850 to 2200): fill in one end or both. A show counts by the year it first aired.
- **Lowest rating (out of 10)** (0 to 10, decimals allowed): uses the TMDB rating to one decimal, so a 6.96 counts
  as 7.0. 0 is no limit. With a limit set, a title with no TMDB votes is dropped.

What to expect:

- A title whose year, rating or length TMDB doesn't know is kept. So is one TMDB fails to answer for, and
  after five failures in a row Shortlist keeps the rest of that row's titles unchecked.
- The limits also apply to the top-rated titles a new person gets. Requests from a limited row follow its
  year and rating limits, but not its length.
- Changing a limit rebuilds the row on its next run. It adds no AI cost.
- A tight limit can leave a row short. The run shows dropped titles as "outside this row's limits".

## AI instructions

When **AI web search** is one of a row's sources, **AI instructions** under **What goes in** tells the AI
what to look for, such as "prefer award-winning dramas from the last ten years" or "no horror". The
server-wide default is in **Settings → Defaults → Where picks come from → AI web search**. **Write your own** there
starts from Shortlist's wording.

Each row picks one of three modes:

- **Use the default**: the row follows the server-wide text.
- **Add to the default**: the server-wide text, then yours after it.
- **Write your own**: your text replaces the default guidance. Shortlist's fixed parts, listed below,
  still apply.

The text can be up to 2000 characters. `{count}` (how many titles to ask for), `{year}` and `{last_year}`
are filled in. Shortlist always adds today's year, an instruction to search, the title and release year for
every pick, released titles only, and the reply format. Every suggestion is still checked against your
library, watch history and what each person may see.

What to expect:

- Only AI web search reads them. TMDB and Trakt sources on the same row don't.
- With Exa, the instructions decide which of Exa's titles the AI keeps, not what Exa searches for. With
  SearXNG or Keenable, they decide which titles the AI picks from the results. With Claude or OpenAI
  searching for themselves, they steer the search too. They also steer Gemini's answer.
- They have no effect with no AI provider (Exa's titles are then used as found), or with a provider that
  can't search, such as a local model, and no search service chosen in **Settings → Connections**.
- Changing them rebuilds the row on its next run.
- Rows with different instructions can't share one AI web search, so a row may cost its own AI call per
  person each run.

The editor's preview shows what the AI will be sent.
