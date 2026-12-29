---
title: Plex watch history, and what Plex uses it for
description: Where to see your own and everyone else's Plex watch history, which rows use it, and how to get recommendations based on what each person has watched.
heading: "Plex watch history: where to see it, and how to get recommendations from it"
updated: 2026-12-29
byline: true
---

## Where to see watch history

Your own:

- **On your profile.** Select your picture, then your profile. **Watch History** lists what you've played or marked as
  watched, on any server. Titles from a personal server are included only if you turn on
  **Settings → Account → Sync My Watch State and Ratings**.

Everyone's, if you own the server:

- **In Plex Web**, open **Settings → Dashboard** under your server's name. **Play History** can be filtered by
  person and by film or show, and **View Full History** opens the whole list. It needs Plex Pass.
- **In [Tautulli](https://tautulli.com/)**, a free monitoring app. It keeps its own record from the day you install it.

What other people see on someone's profile depends on that person's
[privacy settings](https://support.plex.tv/articles/profile/).

## What Plex uses it for

Plex keeps watch history for each account, and on your server these follow the person watching:

- **Continue Watching** holds what they've already started.
- **Top Unplayed Movies**, on a movie library's **Recommended** tab, leaves out what they've watched.
- **Start Watching** and **Rediscover**, in a TV library, hold shows they haven't begun and shows they left a while ago.
- An **Unplayed** filter shows their own list. A smart collection
  [can do the same](improve-plex-recommendations.md#smart-collections).

**Discover** suggestions are personal too, but mostly point at streaming services and not your library. Each person
controls them in their own Plex account settings. **Popular in Your
Libraries** counts what everyone on the server watched and shows it to all of them.

What's missing is a row that suggests something new because of what a person watched. Plex users have
[asked for one since 2018](https://forums.plex.tv/t/recommendation-based-on-previously-watched-rated/279808).

## Recommendations from each person's history

[Shortlist](https://github.com/stevezau/shortlist), the tool this site is about, does this on a schedule. Other tools do
parts of it, and [the comparison](plex-recommendation-tools.md) covers them. To build it yourself:

1. Read the history for one person. Either ask the Plex server with the access key that comes with that person's
   share, or read it from Tautulli. Using the owner's history for everyone gives one set of picks under several names.
2. Find titles like the ones they finished. [TMDB](https://www.themoviedb.org/) is the usual source, through shared
   genres, keywords, cast and crew. An AI model can rank the list at the end
   ([what works and what doesn't](plex-ai-recommendations.md)).
3. Keep only titles that are in your library and that they haven't seen.
4. Put the result in a collection and say why each title is there.
5. [Hide the collection from everyone else](plex-per-user-collections.md). Until you do, the whole server sees it.

People with no history need something else in their row, such as recently added or popular titles.

<figure class="shot shot--pair">
  <picture>
    <source media="(max-width: 600px)" srcset="{{ '/images/home-sarah-sm.webp' | relative_url }}" width="600" height="565">
    <img src="{{ '/images/home-sarah.webp' | relative_url }}" width="1000" height="942" loading="lazy"
         alt="Sarah's Home screen in Plex: Movies Picked for You (Fight Club, Parasite, Whiplash, Forrest Gump, Se7en) and TV Shows Picked for You (Severance, The Bear, Succession, Better Call Saul, True Detective).">
  </picture>
  <picture>
    <source media="(max-width: 600px)" srcset="{{ '/images/home-mike-sm.webp' | relative_url }}" width="600" height="565">
    <img src="{{ '/images/home-mike.webp' | relative_url }}" width="1000" height="942" loading="lazy"
         alt="Mike's Home screen in Plex on the same server: TV Shows Picked for You (The Expanse, Peaky Blinders, Ted Lasso, Sherlock, Black Mirror), and none of Sarah's rows.">
  </picture>
  <figcaption>Two people on one server, each with rows built by Shortlist from what they watched. Pictures here are from a test library.</figcaption>
</figure>

<figure class="reasons">
  <ul>
    <li><img src="{{ '/images/poster-fight-club.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>Fight Club</strong><span class="why">Because you watched GoodFellas</span><span class="whose">Sarah's movies row</span></span></li>
    <li><img src="{{ '/images/poster-severance.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>Severance</strong><span class="why">Because you watched Chernobyl</span><span class="whose">Sarah's TV row</span></span></li>
    <li><img src="{{ '/images/poster-the-expanse.webp' | relative_url }}" width="160" height="240" alt="">
      <span><strong>The Expanse</strong><span class="why">Because you watched Breaking Bad</span><span class="whose">Mike's TV row</span></span></li>
  </ul>
  <figcaption>Each pick, the watch that earned it, and whose row it is in.</figcaption>
</figure>

{% include seo-closing.html shot="user-detail-crop.webp" shot_w="1453" shot_h="1025"
   shot_alt="Shortlist's page for one person, sarah: her Picked for You row of films, each with its reason, such as Fight Club, because you watched GoodFellas."
   shot_caption="Sarah's page in Shortlist, with the reason for each pick." %}

## Related

- [How to improve Plex recommendations](improve-plex-recommendations.md): the settings to change first
- [Netflix-style rows on Plex](plex-how-to.md#netflix-style-rows)
- [How a row is filled](guides/rows/how-a-row-is-filled.md) in Shortlist
