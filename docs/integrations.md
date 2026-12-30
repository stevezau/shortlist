---
title: "What Shortlist works with: Plex, Radarr, Sonarr and more"
description: "Plex, TMDB and the optional services Shortlist can talk to (Radarr, Sonarr, Overseerr, Trakt, Tautulli, Exa, SearXNG, Keenable, AI providers): what each one adds and which are required."
heading: What it works with
updated: 2026-12-26
---

Plex and a free TMDB key are required. Everything else is optional.

## Required

| Service      | What it does                                        | What you need                                  |
| ------------ | --------------------------------------------------- | ---------------------------------------------- |
| **Plex**     | Where the rows appear, and where watch history comes from | Plex Pass and a current server version, see [Requirements](getting-started.md#requirements) |
| **TMDB**     | Finds titles similar to what someone watched        | A free API key. No card needed.                 |

Plex Pass is needed because only Plex Pass servers can filter shares by label, which keeps rows private.

## Where extra suggestions come from

| Service      | What it adds                                             | What you need                                    |
| ------------ | -------------------------------------------------------- | ------------------------------------------------ |
| **Trakt**    | Titles TMDB misses, from its own lists                    | An API key, which now needs Trakt's paid VIP plan |

## AI

Any of these, or none. Shortlist writes the reason next to each pick itself. See
[AI and cost](guides/ai.md) for what AI does.

| Service                                              | What you need                                   |
| ---------------------------------------------------- | ----------------------------------------------- |
| **AI plan**                                          | A sign-in to ChatGPT, Claude, GitHub Copilot, Grok or Google AI. It [covers only some features](guides/ai.md#use-an-ai-plan) |
| **OpenRouter**                                       | A sign-in, billed by use                         |
| **Claude, GPT, Gemini**                               | An API key from that company                     |
| **Ollama, llama.cpp, LM Studio, vLLM, LocalAI**       | A model you run yourself, no key                 |

OpenRouter, an API key and your own server replace each other.

For web search, use your provider's own search (with a Claude or OpenAI key), Exa, SearXNG or
Keenable. Gemini answers from what it already knows. OpenRouter and a model you run yourself need one of the last three. [AI and cost](guides/ai.md#the-source-that-uses-ai)
compares them.

## Getting missing titles

Shortlist can ask for titles your people want that the server doesn't have. Pick one route:

| Service                      | What it does                                                                   |
| ---------------------------- | ------------------------------------------------------------------------------ |
| **Radarr / Sonarr**          | Shortlist adds the title directly, using your quality profile and root folder    |
| **Overseerr / Jellyseerr**   | Shortlist hands the request over, and their profiles and approvals decide |

See [Requests](guides/requests.md). The [Your requests](guides/requests.md#your-requests-rows) row, which
shows each person what they asked for once it is on Plex, works with either.

## Everything else

| Service       | What it does                                                                    |
| ------------- | -------------------------------------------------------------------------------- |
| **Tautulli**  | Friendlier display names. Shortlist reads watch history from Plex directly |
| **MDBList**   | Ratings from IMDb, Rotten Tomatoes, Metacritic and Trakt, with a free API key |
| **A webhook** | Posts JSON to a URL you choose when a run or job needs attention, so an overnight failure isn't silent |

The webhook works with Discord, Slack, Home Assistant, n8n, ntfy, Gotify or anything that accepts a JSON
POST. Add its address on the **Webhook** card in Settings → Connections, then tick the events to send.
Failed runs and privacy problems are ticked to begin with. No message names anybody. See the
[settings reference](reference/settings.md).

Agregarr can add a trailer to Plex as a stand-in for a title the server doesn't have yet, labelled
`trailer-placeholder`. Shortlist reads that label with nothing to set up:

- A trailer play never counts as watching the title.
- A title someone has watched stays watched if it is removed, or moved to a library they can't see, so its
  trailer isn't added to their rows. This applies to watches Shortlist read while they could see it.
- Rows use the real copy when there is one. A title with only a trailer can still go in a row so people
  can ask for it, but a Your requests row never shows a trailer. A TV trailer stops counting once real
  episodes are in Plex.
- For the server owner, Shortlist also asks Plex Discover whether they watched a trailer-only title
  elsewhere. This writes nothing to Plex. Other people's watches can't be read this way.

## What Shortlist does not work with

**Jellyfin and Emby.** Shortlist keeps rows private with Plex share filters, which neither has.
