---
title: "Where picks come from, refresh and blocking"
description: Where candidate titles come from, how often a row changes, how to override any of it per row or per person, and how to stop one watch skewing someone's picks.
heading: Where picks come from, refresh and blocking
redirect_from:
  - /guides/picks/
---

## Recommendation sources

**Settings → Defaults → Where picks come from** sets where candidate titles come from. Every enabled source
feeds one pool. Shortlist ranks the titles that are in your library.

- **Similar titles (TMDB)**: titles TMDB says are similar to what each person watched.
- **Popular in their favourite genres (TMDB)**: popular, well-rated titles in the genres each person watches.
- **Similar titles in your library**: titles you already have that are most like what each person watched. It never
  asks for new ones. Until the next release it's only in the `:dev` image. See
  [Similar titles in your library](#from-your-library).
- **Related titles (Trakt)**: "what to watch next" picks that TMDB's list often misses. Needs a Trakt API
  key (Connections), which Trakt charges for (VIP).
- **AI web search**: current titles from the live web, searched by your AI provider, Exa, SearXNG or
  Keenable (**Settings → Connections → AI web search**). See [AI and cost](ai.md).
- **AI names similar titles**: your AI provider names titles like each one a person watched, and Shortlist keeps the
  ones in your libraries. Off by default. It is sent that title and year, with titles from your libraries and their
  genres, never a name or a watch history. One list per title is shared by everyone and kept for 90 days, and a run
  makes at most 30 new ones. Titles you don't have can show up in [Requests](requests.md).

Similar titles (TMDB), Popular in their favourite genres (TMDB) and Similar titles in your library are on by default.
If you have saved your own list of sources, switch on **Similar titles in your library** there to add it.

If none of a row's sources is set up, the row is left as it is and the run says what is missing.

Each row also chooses its **Libraries**: one Plex collection per library you tick (all by default). See
[A row in more than one library](rows/how-a-row-is-filled.md#a-row-in-more-than-one-library).

### Similar titles in your library {#from-your-library}

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

Shortlist reads what each film and show in your libraries is about: title, year, genres, director, cast,
tagline and plot. It works out which titles are alike on your own server, with no key, no cost and nothing
sent to an AI service. The model it uses ([mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir) by
MongoDB, Apache 2.0) comes inside the Docker image.

The source offers the 20 closest titles to each title a person watched. The same comparison is used by
**Because you just finished** rows, **AI names similar titles**, and the library search of
[AI rows with a new list on a schedule](ai.md#ai-rows-with-a-new-list-on-a-schedule), which can search by a description such as "a slow, sad film about grief".

The first read of a big library takes several minutes. It runs at low priority, and later reads cover only new
or changed titles. The source adds nothing until 80% of the titles a row draws from have been read. **Where picks
come from** shows how many are done.

When Plex reports a title added, changed or removed, Shortlist catches up within about a minute. The
**Index your libraries** job on **Activity → Jobs** also checks every 6 hours, to catch anything missed.

To stop the reading, switch off **Compare titles by what they are about** under **Where picks come from**. Similar titles in
your library is then unavailable, and the features above match words instead.

### How often rows rebuild, already-watched, and cost

**Settings → Defaults → Refresh & variety** holds these. Those after **Already-watched titles** except
**Recent releases** are under **More recommendation controls**.

- **Titles refresh every**: days between rebuilds (default `8`; `1` is nightly, `0` never). A rebuild swaps
  about the weakest third of the picks. A row that isn't due doesn't change, even if it runs.
- **Already-watched titles**: how much of a row may be titles they have finished. At 0% (the default),
  finished titles and started shows are left out. Above 0%, finished titles are listed last, unless the row
  has another order.
- **Recent releases** (default 50%): how strongly newer titles are favoured. The slider's left half favours
  older ones, and the middle ignores age. It never removes titles: for that, use **Released between** in
  [a row's limits](rows/how-a-row-is-filled.md#length-year-and-rating-limits). A show counts by its first-air
  year. With your AI provider's own search, the AI is also asked for titles in that direction.
- **Hold for inactive people** (days, `0` is off): a row that is due is left alone while its person has
  watched nothing since it was built, until it is this many days old. Set it higher than **Titles refresh
  every**, or it does nothing (Settings warns you). A row named after a watch refreshes nightly, so any hold
  above one day works there. Shared rows and rows that take turns never hold, and changing a setting that
  decides the titles, including blocking a watch, ends a hold. The run shows a held row under **Delivered**.
- **Recent watches to match** (default 30, at least 5 here, 1 on a row): how many recent watches every
  source searches from.
- **Recent watches for AI web search**: how many of those AI web search looks up, one cached search each.
  With Exa, SearXNG or Keenable this is the main cost control. It has no effect with your AI provider's own
  search.
- **History for AI web search** (default **Recent only**): adds long-time favourites (films watched twice or
  more, shows finished or with 20+ episodes watched, anything rated 4 stars or more) and older watches. With
  Exa, SearXNG or Keenable each is one more search. **Older watches from** limits how far back they reach.

### If a watched title still gets recommended

Run **Activity → Jobs → Sync watch history**, then run the row again. A title marked watched after the last
run stays in until the next one. See [Troubleshooting](troubleshooting.md) for other causes.

### Any row can override all of this

Open a row (Rows → Edit) to override:

| In the row editor                                    | What it overrides                                                                         |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| **Recommendation sources**                           | Choose **Choose for this row** and tick its sources                                       |
| **Libraries**                                        | Which Plex libraries it builds in and recommends from                                     |
| **Titles refresh every**, **Already-watched titles** | How often it changes, and how much already-watched it allows                              |
| **Hold for inactive people**                         | How long it waits while its person watches nothing                                        |
| **Recent releases**                                  | How much release date counts                                                              |
| **How many titles**, **Audience**                    | Size, and who gets it                                                                     |
| **Recent watches to match**                          | How many recent watches it searches from                                                  |
| **Recent watches for AI web search**                 | How many of them AI web search looks up (only on rows using it)                           |
| **History for AI web search**                        | Which favourites and older watches it adds (only on rows using it)                        |
| **Request tag (optional)**                           | The Radarr or Sonarr tag on titles requested for this row's audience                      |

A setting with a **Change** button (for sources, **Use global default**) follows Settings. The default
Picked for You row takes its name and size from **Settings → Defaults → Row defaults**.

For one person on one row, open **Users → a person** and use **Customize for this person**: row size, and on
rows using AI web search, recent watches and history. Their value wins over the row's.

These changes apply to Plex without waiting for a run. Titles stay in your library.

- **Deleting** or **switching off** a row removes its collections. Switching off keeps the settings.
- **Remove from Plex** (under **Remove or delete**) clears the collections and keeps the row.
- **Renaming** a row renames every person's collection.
- **Disabling a person**, or dropping them from a row's audience, removes their collections.

## Search your library

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

The **Library** page searches the films and shows on your server, and says how many there are and when Shortlist
last checked them. **Check now** reads your libraries again.

- Type a title, a person, a genre, or a description such as "people stranded in space", and press **Search**.
  When no title has those words, it shows the closest names, so a misspelled title is still found. Choose films,
  shows or both. It looks through titles, plots, genres, directors and main cast. Nothing leaves your server unless you
  [search with your AI](#search-with-your-ai).
- Type a title's exact name, such as "Heat", and a section such as **Titles like Heat (1995)** also lists the titles
  you own that are most like it.
- Say "like" and a title to find ones close to it. To leave out a title, a genre, a person or a thing in the story, add
  a comma or "but", then "without" or "not". Use "without" for a thing of more than one word. "Films like The Matrix but
  not Inception" and "small towns, without serial killers" both work. What it understood shows as tags above the results. Click a tag to take that part off.
  Your words stay in the box.
- **More like this** lists the titles closest to one you found.
- **Make an AI row from this** opens a new [AI row](ai.md#ai-rows-with-a-new-list-on-a-schedule) with your words filled in. Your
  filters go in as words too, such as "released 2001 or later".
- **For** picks titles for [one person](#pick-for-someone), with a connected AI.

Under the search box, **Filters** opens filters for IMDb score, genre, age rating, country, year and length. You can
also sort the results.
With a filter set you can search without typing anything. Typing something like "new sci-fi films, highly rated",
"horror 2026" or "comedies under 90 minutes" and pressing **Search** sets those filters for you. "New" means the last
2 years. "Highly rated", "top rated" and "acclaimed" mean an IMDb score of 7 or higher. A genre spelled
slightly wrong, such as "horor films", still counts. Each filter shows as a tag. Your next search clears the
ones you typed and keeps the ones you picked from a menu.

For a show, the length is that of its usual episode. Filtering by length leaves out titles Plex gives no length for.

Each result shows its length, age rating, IMDb score and Rotten Tomatoes scores, where known. Shortlist reads the scores
from Plex and checks them again after 30 days. On a large library the first read takes more than one pass.
Filtering by IMDb score leaves out titles that have none.

### Search with your AI

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

With a [connected AI](ai.md#connect-an-ai) you can search by mood, by what a story is like, or by several things at once.
"Feel good film for a rainy Sunday, nothing too long" and "slow burn detective shows set somewhere cold" both work,
spelling mistakes included.

The first time you search like that, Shortlist asks **Let your AI help with searches?** Until you click **Turn on**, your
AI gets a search only when you [pick for someone](#pick-for-someone) or [look further](#look-further). You can change your
answer under **Settings → Connections**, in **AI**.

The usual results show first. Your AI's list replaces them a few seconds later, with a tag for each filter it
understood, such as **110 minutes or shorter**. These skip the AI: a title's name or its first words, and a search
that is only filters, "like" or "without".

Your AI is sent the words you type, the filters you set, and the names of your genres and countries. It isn't sent your
titles or anything about people. Each new search is one small request to your AI. Picking for someone and looking
further do send titles.

### Pick for someone

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

Set **For** to a person and press **Search**. Your AI reads what they watched and what is on their Watchlist, looks
first at titles close to what they watched lately, and leaves out titles they have watched. "New films they would like" is
enough to go on. It takes a minute or two, and each look-up shows as it happens: what the AI asked for and what came back.
**For** and the filters stay as they are until it is done.

You get titles from your library with a reason for each. Open **How it got here** to see each look-up, and
click a count such as **31 titles** to see up to 40 of them. **Make an AI row from this** opens a new
[AI row](ai.md#ai-rows-with-a-new-list-on-a-schedule) for that person with your request, which asks again every 7 days.

This longer search follows **Recent releases** under **Settings → Defaults → Refresh & variety**. If that leans towards
newer titles and you want older ones too, say "any year".

An answer is kept for up to 30 days. Nothing is written to Plex. Each request costs tokens. The
[FAQ](../faq.md#what-information-is-sent-to-the-ai) lists what is sent.

### Look further

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

**Look further** is under the results of a search for **Anyone**, unless you typed a title's name or only set filters.
Click it and your AI does the same longer search on the same words, for nobody in particular. An AI row made from it is for everyone. The first results stay below
while it works, and **Back to the first results** returns to them afterwards.

<figure class="shot">
  <img src="{{ '/images/library.webp' | relative_url }}" width="1440" height="970" loading="lazy"
       alt="The Library page after Look further. The search is A tense thriller for tonight. Below it are eight films from the library, each with a reason, starting with Se7en: Two detectives hunt a killer who works through the seven deadly sins.">
  <figcaption>What <strong>Look further</strong> found on the <strong>Library</strong> page.</figcaption>
</figure>

## Blocking a watch

Block a watch that isn't really them, such as a film put on for someone else. It stays in their history and
stops shaping their picks.

Block it on a run's **How we picked** page, or under **Users → a person → Settings → Blocked titles** for a
title you can't find in a run. Blocks are per person. A shared row has its own server-wide block list.

## Letting people block their own

With **Respect Plex ratings** on (Settings → Defaults → Refresh & variety → More recommendation controls),
a title someone rates 1 star or gives a thumbs-down in Plex stops being used to find similar things for
them. You can change that star level there.

- Only a low rating acts, and it applies from the next sync.
- It only matters for a title a row would search from. Disliking a film from two years ago changes nothing.
- Shared rows ignore ratings and personal blocks.
- Ratings written by another tool, such as Kometa's rating sync, are ignored. A person's page says when this
  is happening to their account.

**Users → a person → Watched** shows their ratings and which titles are left out. In a run's **How we
picked**, the **Watched recently** step says what ratings did that time.
