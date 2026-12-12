---
title: "What Shortlist works with: Plex, Radarr, Sonarr and more"
description: "Plex, TMDB and the optional services Shortlist can talk to (Radarr, Sonarr, Overseerr, Trakt, Tautulli, Exa, SearXNG, Keenable, AI providers): what each one adds and which are required."
heading: What it works with
updated: 2026-12-02
---

Plex and a free TMDB key are required. Everything else is optional.

## Required

| Service      | What it does                                        | What you need                                  |
| ------------ | --------------------------------------------------- | ---------------------------------------------- |
| **Plex**     | Where the rows appear, and where watch history comes from | Plex Pass and a current server version, see [Requirements](getting-started.md#requirements) |
| **TMDB**     | Finds titles similar to what someone watched        | A free API key. No card needed.                 |

Plex Pass is required: the label-filter feature that keeps one person's row private is only available
on Plex Pass servers.

## Where extra suggestions come from

| Service      | What it adds                                             | What you need                                    |
| ------------ | -------------------------------------------------------- | ------------------------------------------------ |
| **Trakt**    | Titles TMDB misses, from its own lists                    | An API key, which now needs Trakt's paid VIP plan |
| **MDBList**  | Ratings from IMDb, Rotten Tomatoes, Metacritic and Trakt  | A free API key                                    |

## AI providers

Any one of these, or none. A model is used for web search and AI rows only. Shortlist writes the reason next to each pick itself.

| Service                                              | What you need                        |
| ---------------------------------------------------- | ------------------------------------ |
| **Claude, GPT, Gemini**                               | An API key for that provider          |
| **Ollama, llama.cpp, LM Studio, vLLM, LocalAI**       | A model you run yourself, no key      |

If you want a model to search the web before it answers:

| Service                        | What you need                                              |
| ------------------------------ | ---------------------------------------------------------- |
| **Your provider's own search** | Nothing extra. Claude, GPT and Gemini can search on their own |
| **Exa**                        | A hosted search API and an account                          |
| **SearXNG**                    | Search you host yourself. No account, no key.               |
| **Keenable**                   | Hosted search. No key needed; 1,000 searches an hour        |

A model you run yourself cannot search on its own, so it needs Exa, SearXNG or Keenable. SearXNG needs
no account and sends nothing to a third party. Keenable needs no account and nothing to run.

## Getting missing titles

When a row wants something the server doesn't have, Shortlist can ask for it. Pick one route:

| Service                      | What it does                                                                   |
| ---------------------------- | ------------------------------------------------------------------------------ |
| **Radarr / Sonarr**          | Shortlist adds the title directly, using your quality profile and root folder    |
| **Overseerr / Jellyseerr**   | Shortlist hands the request over, and their profiles and approvals decide |

Overseerr and Jellyseerr are the same integration. Use one route or the other, not both. See
[Requests](guides/requests.md). The **Your requests** row, which shows each person what they asked for
once it is on Plex, is described under [Your requests rows](guides/requests.md#your-requests-rows).

## Everything else

| Service       | What it does                                                                    |
| ------------- | -------------------------------------------------------------------------------- |
| **Tautulli**  | Friendlier display names. Shortlist reads watch history from Plex directly |
| **A webhook** | Posts JSON to a URL you choose when a run or job needs attention, so an overnight failure isn't silent |

The webhook works with Discord, Slack, Home Assistant, n8n, ntfy, Gotify or anything that accepts a
JSON POST. Add its address on the **Webhook** card in Settings → Connections, then tick the events to
send. A failed run and a privacy problem are ticked to begin with. No message names anybody. If your
receiver needs a key, give a header name and value on the same card. See the
[settings reference](reference/settings.md).

Agregarr can add a trailer to Plex as a stand-in for a title the server doesn't have yet, labelled
`trailer-placeholder`. Shortlist reads that label with nothing to set up.

If someone watched a film or show and it is later removed, Shortlist still counts it as watched, so its
Agregarr trailer is not added to their rows. A watch also stays when the title is still on the server but
only in a library they can't see. This only keeps watches Shortlist read while the title was in a library
they could see. A play of a trailer never counts as watching it.

When a title has both the real copy and a trailer, rows point at the real copy. A title with only a trailer
can still go in a row so people can ask for it, but a "Your requests" row never shows a trailer as the
title someone asked for. A TV trailer stops counting once the show's real episodes are in Plex.

Plex doesn't record an account's watches on a trailer, so a title the server owner watched elsewhere looks
unwatched while the server holds only its trailer. On each run, Shortlist asks Plex Discover about those titles
for the owner: a film the owner watched counts as watched, and a show they watched any of counts the same as a show they watched here. This
needs no setup and writes nothing to Plex. Other people's watches can't be read this way, so their rows still
count a trailer as unwatched.

## What Shortlist does not work with

**Jellyfin and Emby.** Plex only: the privacy mechanism uses Plex share filters, which neither has.
