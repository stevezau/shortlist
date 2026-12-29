---
title: Pick a movie for a group from your Plex library
description: Ways to choose what to watch on Plex, from a random film in two clicks to swiping apps for a group, and how to find a film none of you has seen.
heading: How to pick a film to watch together on Plex
updated: 2026-12-29
byline: true
---

| What you want                               | Use                                                        |
| ------------------------------------------- | ---------------------------------------------------------- |
| A random film, right now                    | [Plex's filters and Shuffle](#a-random-film)               |
| Everyone votes on their phone               | [What to Watch on Plex, KinoSwipe or Matcharr](#vote-on-it) |
| A film nobody in the room has seen          | [Shortlist's movie night](#a-film-none-of-you-has-seen)    |
| To watch at the same time in different homes | [Plex's Watch Together](#watching-in-different-homes)      |

## A random film

Plex can do this without anything installed. In Plex Web:

1. Open the movie library and choose the **Unplayed** filter.
2. Use **Custom filter…** to add more, such as a genre or a year.
3. Press **Shuffle**. Plex plays the filtered films in random order. Skip until you like one.

**Unplayed** means unplayed by the account you are signed in with. It knows nothing about the others in the room.

## Vote on it

These apps show everyone the same films to swipe on, and stop when you agree. Each runs on your server in Docker.

- [What to Watch on Plex](https://github.com/netplexflix/What-to-watch-on-Plex) can stop at the first film everyone likes,
  or collect a few and hold a vote. People join with a link or a QR code. It covers shows too, and anyone who signs in with
  Plex has titles they've watched left out of their own cards.
- [KinoSwipe](https://github.com/Bergasha/kino-swipe) works with Plex and Jellyfin.
- [Matcharr](https://github.com/IPandral/Matcharr) also works with both. People join with a code and need no account.

MovieMatch, which older threads recommend, has had no release since 2021.

## A film none of you has seen

Plex has no filter for this. Watched marks belong to each account, and a filter reads one account at a time.

[Shortlist](https://github.com/stevezau/shortlist) reads each person's history from your server, so it can compare them.
Choose who is watching and it lists films in your library that none of them has seen and all of them are allowed to
watch. With an AI connected you can also say what you're in the mood for.

The films go in a row on the Home screen of the people you picked, hidden from the other people you share
with, and the row is removed the morning after. You can still find it in the library as the owner.
[Movie night together](guides/rows.md#movie-night-together) has the steps. It comes with the next release. Until then it is
in the [`:dev` image](getting-started.md#release-channels).

<figure class="shot">
  <img src="{{ '/images/movie-night.webp' | relative_url }}" width="1440" height="918" loading="lazy"
       alt="Shortlist's Movie night page: two people picked, a box for the mood, when the row ends, and twelve films neither of them has seen.">
  <figcaption>Two people picked, and films neither has seen. Pictures here are from a test library.</figcaption>
</figure>

Without Shortlist, the closest you can get is a swiping app where everyone signs in with Plex.

A film someone watched elsewhere, such as at the cinema or on Netflix, still counts as unseen unless they marked it as
watched in Plex.

## Watching in different homes

[Watch Together](https://support.plex.tv/articles/watch-together/) plays the same film for everyone in step. Plex
[brought it back to its new apps](https://www.plex.tv/blog/watch-together-is-back-what-else-did-we-ship-in-2026/) in
December 2026. You need to be friends on Plex, and they need access to the film. It doesn't help you choose one.

## Related

- [Christmas and Halloween rows in Plex](plex-christmas-halloween-rows.md)
- [How to improve Plex recommendations](improve-plex-recommendations.md)
- [Plex recommendation tools compared](plex-recommendation-tools.md)
