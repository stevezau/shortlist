---
title: Plex how-to guides
description: What Plex does about recommendations, watch history, per-user rows, Watchlist requests and seasonal films, and how far you can get by hand.
heading: Plex how-to
updated: 2026-12-29
byline: true
redirect_from:
  - /plex-netflix-style-recommendations/
---

These pages explain what Plex does by itself, how far you can get by hand, and which tools do the rest. For Shortlist's
own screens, see the [Guides](guides.md).

| The question                                          | The page                                                                    |
| ----------------------------------------------------- | --------------------------------------------------------------------------- |
| My recommendations are bad. What can I change?        | [How to improve Plex recommendations](improve-plex-recommendations.md)      |
| Where do I see watch history, and can Plex recommend from it? | [Plex watch history](plex-recommendations-watch-history.md)         |
| Can I make a collection only one person can see?      | [Per-user collections](plex-per-user-collections.md)                        |
| Can people request films from their Plex Watchlist?   | [Watchlist requests](plex-watchlist-requests.md)                            |
| How do I get Christmas or Halloween rows?             | [Christmas and Halloween rows](plex-christmas-halloween-rows.md)            |
| What should we watch tonight?                         | [Pick a film for a group](plex-movie-night.md)                              |
| How do I get rows that feel like Netflix's?           | [Netflix-style rows](#netflix-style-rows)                                   |
| Does AI help here?                                    | [AI recommendations for Plex](plex-ai-recommendations.md)                   |
| Which tool should I install?                          | [Plex recommendation tools compared](plex-recommendation-tools.md)          |

## Netflix-style rows

Netflix-style rows have four parts: different rows per person, a stated reason on each, rows that
change, and titles you can play now. Your library already covers the last one.
[Building them from watch history](plex-recommendations-watch-history.md#recommendations-from-each-persons-history) covers
the first.

- Name the row after its reason. A collection has a title and a summary, so a row can be called
  "Because you watched Arrival" with a summary for each pick. The reason is also how you debug a bad pick.
- Vary the row on purpose. The same history scored the same way gives the same row every night. Rotate
  which watch drives the row, sample from a larger pool than the row holds, or weight recent watches
  more heavily.

Two limits stay whatever you build. The server owner sees every row, and films and shows need
separate rows. [Per-user collections](plex-per-user-collections.md#two-things-to-watch-out-for)
explains both.

Label hiding needs a recent Plex Media Server and Plex Pass. See [Requirements](getting-started.md#requirements).
