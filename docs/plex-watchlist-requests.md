---
title: Request movies and shows from a Plex Watchlist
description: Plex doesn't send Watchlists to Radarr or Sonarr by itself. How to do it with Seerr, Pulsarr, Radarr's and Sonarr's own lists or Shortlist, and what each one needs from the people on your server.
heading: How to turn Plex Watchlists into requests
updated: 2026-12-30
byline: true
---

Someone adds a film to their Watchlist in the Plex app, and it turns up on your server. Plex can't do that alone,
so another tool has to read the Watchlists and pass the titles to Radarr or Sonarr.

| Your situation                                                     | Use                                                      |
| ------------------------------------------------------------------ | -------------------------------------------------------- |
| Your people already sign in to Seerr                               | [Seerr's Watchlist setting](#seerr)                      |
| You want people to ask from the Plex app, with no other login      | [Pulsarr](#pulsarr)                                      |
| Only your own Watchlist matters                                    | [The list built into Radarr and Sonarr](#radarr-and-sonarr) |
| You also want each person shown titles they might like to ask for  | [Shortlist](#shortlist)                                  |

## Check the privacy settings first

A Watchlist belongs to a person's Plex account, and each person decides who can see it. Pulsarr, Ombi and Shortlist
read Watchlists as the server owner, so two things have to be true:

- The person is your **friend** on Plex. Sharing a library with someone and being their friend are separate.
- Their Watchlist is visible to friends. In Plex they open their
  [profile](https://support.plex.tv/articles/profile/), then the privacy settings, and set Watchlist to **Friends Only** or
  wider. A private Watchlist looks the same as an empty one.

Seerr signs in as each person, so neither applies there. Shortlist can also read the list of anyone who has signed in to
your Overseerr or Seerr.

Managed accounts in a Plex Home can't sign in by themselves, so don't expect any of these tools to read their lists.

## Seerr

[Seerr](https://docs.seerr.dev/using-seerr/plex/watchlist-auto-request/) replaces Overseerr and Jellyseerr. If you
still run Overseerr, move to Seerr: Overseerr is archived and gets no more updates.

1. The person signs in to Seerr once with their Plex account.
2. You open **Users**, choose the person, then **Permissions**, and turn on **Auto-Request**,
   **Auto-Request Movies** and **Auto-Request Series**.
3. The person opens their own profile settings in Seerr and turns on **Auto-Request Movies** and
   **Auto-Request Series**. Both your step and theirs are needed.

Seerr then checks every 3 minutes. Requests wait for you unless you also turn on **Auto-Approve**. Quotas
count, and 4K has to be requested by hand.

## Pulsarr

[Pulsarr](https://github.com/jamcalli/Pulsarr) was built for this one job. You connect it to your Plex account,
Radarr and Sonarr, and it reads your Watchlist and your friends'. Your people do nothing outside the Plex app.

New titles arrive within seconds if you have Plex Pass, and in about five minutes if you don't. You can hold
requests for approval, set quotas, and route titles to different Radarr or Sonarr instances.

## Radarr and Sonarr

Both can read a Watchlist without another tool.

1. In Radarr or Sonarr, go to **Settings → Import Lists** and add a **Plex Watchlist** list.
2. In Radarr, turn on **Enable**. It is off at first.
3. Turn on **Search on Add** in Radarr, or **Search for Missing Episodes** in Sonarr. Both are off at first, and without
   them a title is added but nothing goes looking for it.
4. Choose a **Root Folder**, then sign in with the Plex account whose list you want.
5. Repeat for each person. Every list needs that person's own sign-in.

Lists are read every 6 hours, and titles are added without asking you. That suits one or two people.

## Ombi

[Ombi](https://docs.ombi.app/settings/plex/) also imports Watchlists from you and your Plex friends, once an hour by
default. Its request limits and approval rules apply. If you already run it, look there before adding a tool.

## Shortlist

[Shortlist](https://github.com/stevezau/shortlist) is mainly for recommendations: each person gets rows on their Plex
Home screen picked from what they've watched. It can also show people titles your server doesn't have, in Plex or in an
email, and treat adding one to their Watchlist as asking for it.

Turn on **Find missing titles**, then choose what happens under **Settings → Requests → Basics**.
A new title can wait for your approval, or be sent to Radarr, Sonarr or Overseerr. Each person has a weekly limit, 5 by default. With Plex Pass, Shortlist notices a new title from you or a Plex friend within seconds. Otherwise it checks every 30 minutes.
[Titles from Plex Watchlists](guides/requests.md#titles-from-plex-watchlists) has the details.

Watchlist requests come with the next release. Until then they are in the
[`:dev` image](getting-started.md#release-channels).

If you only want Watchlists turned into requests, use Pulsarr or Seerr. They check far more often.

<figure class="shot">
  <img src="{{ '/images/email-request.webp' | relative_url }}" width="394" height="916" loading="lazy"
       alt="An email titled 4 films and shows you might like. Fight Club, Severance and Parasite have a Watch on Plex button. Under Request this one, Anatomy of a Fall says to open it in Plex and add it to the Watchlist.">
  <figcaption>Shortlist's email to one person: titles to watch now, then titles to ask for. Pictures here are from a test library.</figcaption>
</figure>

## When a title doesn't arrive

- The list looks empty to the tool. Check the person's Plex privacy setting and that you are friends.
- The title is waiting for approval in the tool that read it.
- Radarr or Sonarr has it on an import-exclusion list, usually because it was deleted once.
- The library uses an old or third-party metadata agent. Plex supports the Watchlist only on libraries that use its
  own [Plex Movie and Plex TV Series agents](https://support.plex.tv/articles/universal-watchlist/).

## Related

- [Plex recommendation tools compared](plex-recommendation-tools.md)
- [Requests in Shortlist](guides/requests.md): Radarr, Sonarr and Overseerr settings
