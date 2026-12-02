---
title: Plex how-to guides
description: How Plex handles recommendations and per-user rows, how to build rows from each person's watch history yourself, and where the manual methods stop scaling.
heading: Plex how-to
updated: 2026-12-02
byline: true
redirect_from:
  - /plex-recommendations-watch-history/
  - /plex-netflix-style-recommendations/
---

These pages explain what Plex itself does about recommendations and per-user rows, and how far you
can get by hand. For Shortlist's own screens, see the [Guides](guides.md).

| The question                                          | The page                                                                    |
| ----------------------------------------------------- | --------------------------------------------------------------------------- |
| My recommendations are bad. What can I change?        | [How to improve Plex recommendations](improve-plex-recommendations.md)      |
| Can Plex recommend things based on what I've watched? | [Watch history](#what-plex-does-with-watch-history)                         |
| How do I get rows that feel like Netflix's?           | [Netflix-style rows](#netflix-style-rows)                                   |
| Can each user have their own home screen rows?        | [Per-user collections](plex-per-user-collections.md)                        |
| Can I make a collection only one person can see?      | [Per-user collections](plex-per-user-collections.md)                        |
| Can Kometa give each user their own recommendations?  | [Kometa in the tools comparison](plex-recommendation-tools.md#kometa)       |
| Does AI help here?                                    | [AI recommendations for Plex](plex-ai-recommendations.md)                   |
| Which tool should I install?                          | [Plex recommendation tools compared](plex-recommendation-tools.md)          |

## What Plex does with watch history

Plex records watch history per account, but it only uses it in two places.

- Continue Watching and Up Next are personal. They only contain things you have already started.
- Discover suggestions are personal, but they mostly point at streaming services, not your library. The
  setting that controls them is in your Plex account profile, not on the server.

Every other row on the server is the same for everyone with access to the library: Recommended, Home
shelves, genre rows, Recently Added and anything an admin has published. Two people opening the same
library see the same rows in the same order, whatever either of them has watched. No Plex setting
changes that.

The one thing Plex does evaluate per account is the share filter, including its label restrictions.
That is what makes a per-user row possible. [Per-user collections](plex-per-user-collections.md)
covers it.

## Build rows from watch history yourself

The history exists and you can read it per person. There are two routes:

- Ask the Plex server directly with each share's own access key. When someone accepts a share, it
  comes with a key that identifies them, so history read with it is that person's. Shortlist uses this
  route.
- [Tautulli](https://tautulli.com/) keeps per-user history and exposes it over its API. It identifies
  people by display name, which breaks down if someone renames themselves or shares a name with
  someone else.

From there the job is: take what a person watched, find similar titles that are already in your
library, drop anything they have seen, and put the result in a collection. Similarity usually comes
from [TMDB](https://www.themoviedb.org/) (shared genres, keywords, cast, crew) or a service like
Trakt, optionally with an AI model ranking the shortlist at the end.

The collection you just built is visible to everyone with access to that library. Hiding it from
everyone but one person is covered in [per-user collections](plex-per-user-collections.md).

A usable result needs five things:

- Every pick exists in your library. Candidates come from your library, not from a model's memory
  (see [AI recommendations](plex-ai-recommendations.md)).
- History is read per person. Using the admin's history for everyone gives one set of picks under
  several names.
- Rows change from night to night. A row rebuilt from unchanged history should still rotate its picks.
- Each pick says why, such as "Because you watched Arrival". It is also how you debug a bad pick.
- New people with no history get a fallback such as library-popular or recently added titles, not an
  empty row.

<figure class="shot shot--pair">
  <picture>
    <source media="(max-width: 600px)" srcset="{{ '/images/home-sarah-sm.webp' | relative_url }}" width="600" height="565">
    <img src="{{ '/images/home-sarah.webp' | relative_url }}" width="1000" height="942"
         alt="Sarah's Home screen in Plex: Movies Picked for You (Fight Club, Parasite, Whiplash, Forrest Gump, Se7en) and TV Shows Picked for You (Severance, The Bear, Succession, Better Call Saul, True Detective).">
  </picture>
  <picture>
    <source media="(max-width: 600px)" srcset="{{ '/images/home-mike-sm.webp' | relative_url }}" width="600" height="565">
    <img src="{{ '/images/home-mike.webp' | relative_url }}" width="1000" height="942" loading="lazy"
         alt="Mike's Home screen in Plex on the same server: TV Shows Picked for You (The Expanse, Peaky Blinders, Ted Lasso, Sherlock, Black Mirror), and none of Sarah's rows.">
  </picture>
  <figcaption>Two accounts, one server, one library. Each row carries its owner's label, such as <code>shortlist_sarah</code>, and every other account's share filter excludes it.</figcaption>
</figure>

<figure class="reasons">
  <ul>
    <li><img src="{{ '/images/poster-fight-club.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>Fight Club</strong><span class="why">Because you watched GoodFellas: more crime and drama</span><span class="whose">Sarah's movies row</span></span></li>
    <li><img src="{{ '/images/poster-severance.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>Severance</strong><span class="why">Because you watched The Wire: more drama and crime</span><span class="whose">Sarah's TV row</span></span></li>
    <li><img src="{{ '/images/poster-the-expanse.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>The Expanse</strong><span class="why">Because you watched Breaking Bad: more drama and crime</span><span class="whose">Mike's TV row</span></span></li>
  </ul>
  <figcaption>Each pick, the watch that earned it, and whose row it is in.</figcaption>
</figure>

## Netflix-style rows

Netflix-style rows have four parts: different rows per person, a stated reason on each, rows that
change, and titles you can play now. Your library already covers the last one.

- Name the row after its reason. A collection has a title and a summary, so a row can be called
  "Because you watched Arrival" with a summary for each pick.
- Vary the row on purpose. The same history scored the same way gives the same row every night. Rotate
  which watch drives the row, sample from a larger pool than the row holds, or weight recent watches
  more heavily.

Two limits stay whatever you build. The server owner sees every row, and films and shows need
separate rows. [Per-user collections](plex-per-user-collections.md#two-things-to-watch-out-for)
explains both.

Label hiding needs a recent Plex Media Server and Plex Pass. See [Requirements](getting-started.md#requirements).
