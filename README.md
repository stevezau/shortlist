<div align="center">

[![Build][build-shield]][build-url]
[![Release][release-shield]][release-url]
[![Coverage][codecov-shield]][codecov-url]
[![Docker Pulls][docker-shield]][docker-url]
[![Image Size][size-shield]][size-url]
[![Stargazers][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![MIT License][license-shield]][license-url]
[![AI-Assisted][ai-shield]][ai-url]
[![Buy me a coffee][kofi-shield]][kofi-url]

</div>

<div align="center">
  <img src="docs/assets/img/logo.svg" alt="" width="110" height="110">

  <h1 align="center">Shortlist</h1>

  <p align="center">
    Personal recommendation rows for everyone on your Plex server, built from each person's own
    watch history and hidden from everyone else.
    <br />
    One Docker container. AI optional.
    <br />
    <br />
    <a href="#quick-start">Quick start</a>
    &middot;
    <a href="https://shortlistapp.dev/">Docs</a>
    &middot;
    <a href="https://github.com/stevezau/shortlist/discussions/categories/q-a">Ask a question</a>
  </p>
</div>

![A "Movies Picked for You" row on Plex](docs/images/plex-picked-for-you.jpg)

<sub>A Picked for You row on a real server. Four watched ticks are painted out.</sub>

## What it does

Shortlist builds rows for each person from their watch history and what's in your library: Picked for You,
Because you watched, Watch it again, seasonal rows for Halloween or Christmas, Popular on this server,
and themed rows like "slow-burn heist films". The rows appear on each person's Plex Home screen, and
nobody sees anyone else's.

## What it supports

- **Plex:** Plex Media Server 1.43.2.10687 or newer, with Plex Pass on the admin account. Plex only.
- **Runs on:** Docker (amd64 and arm64) and Unraid. No native installer.
- **Required:** a free TMDB API key.
- **AI (optional):** Claude, GPT, Gemini, or a local model through Ollama or LM Studio.
- **Web search for AI (optional):** your provider's own search, Exa, SearXNG or Keenable.
- **Requests (optional):** Radarr, Sonarr, Overseerr and Jellyseerr.
- **More sources (optional):** Trakt for more candidates, MDBList for IMDb, Rotten Tomatoes, Metacritic and Trakt
  ratings, Tautulli for display names.
- **Works alongside:** Kometa and Agregarr.

## What it looks like

<img src="docs/images/readme-picks.webp" alt="A person's picks, each with the reason it was chosen" width="100%">

<sub>Each person's picks, with the reason for each.</sub>

<img src="docs/images/readme-dashboard.webp" alt="The dashboard's Impact report" width="100%">

<sub>What people watched from their rows.</sub>

<img src="docs/images/readme-add-row.webp" alt="The Add a row page" width="100%">

<sub>Pick a kind of row and see who gets it.</sub>

<img src="docs/images/readme-rows.webp" alt="The Rows page" width="100%">

<sub>Every row, its audience and schedule.</sub>

<sub>Screenshots are from a test library.</sub>

## Features

- Picked for You, seasonal, themed, movie night and other rows, each with its own audience and schedule.
- Finds titles in your library that are like what someone watched, worked out on your own server.
- AI rows: say what you want, and the AI writes a list from your library, once or every few days.
- Ask Shortlist: ask what people watched, why a title was picked or whether anything is failing, or ask for a change.
  It needs an AI provider, or a ChatGPT, Claude, GitHub Copilot, Grok or Google AI plan with no API key.
- Works without AI. Sign in with OpenRouter or add an API key for themed rows you describe in a sentence, and
  for [web search](https://shortlistapp.dev/guides/ai/) that finds new releases (OpenRouter needs Exa, SearXNG
  or Keenable for it).
- [Seasonal rows](https://shortlistapp.dev/guides/rows/seasonal/) for Halloween, Christmas and other holidays
  you pick appear on their own and hide between seasons.
- Optional requests: picks you don't have go to Radarr, Sonarr or Overseerr, automatically or after
  your OK.
- Optional: people ask for a title by adding it to their Plex Watchlist. A row in Plex can suggest titles your
  server doesn't have, and an email can hold those, titles from each person's own rows, or both.
- A dashboard shows what people watched from their rows.
- Rows go on the Home screen, the Recommended shelf, or both, with your own poster art.
- Safe mode shows what a run would change without writing anything to Plex.
- An AI assistant can view or manage Shortlist over [MCP](https://shortlistapp.dev/guides/assistant-access/),
  with sensitive changes approved by you.

## Privacy and safety

- Every other account is told to hide a person's row before that row reaches the Home screen.
  [How it works](https://shortlistapp.dev/plex-per-user-collections/), and
  [how the filters stay short](https://shortlistapp.dev/reference/concepts/#group-labels) on a big server.
- Plex can't hide rows from the server owner. The owner sees every row in each library's Collections
  tab and Recommended shelf, though not on their own Home screen.
- Shortlist adds to each account's existing share filter and leaves the rest alone. It saves the
  original filters first, and uninstall takes Shortlist's changes back out.
- It only changes collections it created (labelled `shortlist_*`), so Kometa collections and your own
  stay as they are.

## Quick start

You need Docker, Plex Media Server 1.43.2.10687+ with Plex Pass, and a free TMDB API key. Save this
as `docker-compose.yml`:

```yaml
services:
  shortlist:
    image: ghcr.io/stevezau/shortlist:latest
    ports: ["5959:5959"]
    volumes: ["./config:/config"]
    environment:
      - TZ=Etc/UTC
      - PUID=1000
      - PGID=1000
    restart: unless-stopped
```

Run `docker compose up -d`, open `http://your-host:5959` and follow the setup wizard (about ten
minutes). To try it without writing to Plex, add `SHORTLIST_DRY_RUN=1` under `environment:`.

`:latest` is the stable release and `:dev` is the development build. Back up `/config` before switching.
Other install options (`docker run`, Docker Hub, Unraid) are in
[Getting started](https://shortlistapp.dev/getting-started/#other-ways-to-install).

## Documentation

- [Getting started](https://shortlistapp.dev/getting-started/): install, setup wizard, first run
- [Guides](https://shortlistapp.dev/guides/): rows, schedules, requests, AI and cost, troubleshooting
- [Reference](https://shortlistapp.dev/reference/): settings, API, environment variables
- [FAQ](https://shortlistapp.dev/faq/)
- [Tools compared](https://shortlistapp.dev/plex-recommendation-tools/): Shortlist, Kometa,
  Immaculaterr, Curatarr, Diskovarr and others

## Get help

- Something broken: open **Have an issue?** in Shortlist. It runs read-only checks and opens a
  pre-filled GitHub issue with no secrets in it.
- Someone can see a row or watch history that isn't theirs: don't open a public issue.
  [Report it privately](SECURITY.md).
- Questions: [GitHub Discussions](https://github.com/stevezau/shortlist/discussions/categories/q-a).

## Support the project

Star the repo, or support it on [Ko-fi](https://ko-fi.com/stevezau).

## License

MIT © Steven Adams

<!-- The build badge tracks master (the released code). The amber #a06a00 is the brand colour darkened so
     the badges' white text passes WCAG AA. -->

[build-shield]: https://img.shields.io/github/actions/workflow/status/stevezau/shortlist/ci.yml?branch=master&style=for-the-badge&label=build&labelColor=a06a00
[build-url]: https://github.com/stevezau/shortlist/actions/workflows/ci.yml
[release-shield]: https://img.shields.io/github/v/release/stevezau/shortlist?style=for-the-badge&label=release&color=a06a00
[release-url]: https://github.com/stevezau/shortlist/releases
[docker-shield]: https://img.shields.io/docker/pulls/stevezzau/shortlist?style=for-the-badge&color=a06a00
[docker-url]: https://hub.docker.com/r/stevezzau/shortlist
[license-shield]: https://img.shields.io/github/license/stevezau/shortlist.svg?style=for-the-badge&color=a06a00
[license-url]: https://github.com/stevezau/shortlist/blob/master/LICENSE
[ai-shield]: https://img.shields.io/badge/AI--Assisted-Claude%20Code-8A2BE2?style=for-the-badge&logo=anthropic&logoColor=white
[ai-url]: https://claude.com/claude-code
[codecov-shield]: https://img.shields.io/codecov/c/github/stevezau/shortlist?style=for-the-badge&labelColor=a06a00
[codecov-url]: https://codecov.io/gh/stevezau/shortlist
[size-shield]: https://img.shields.io/docker/image-size/stevezzau/shortlist/latest?style=for-the-badge&label=image&color=a06a00
[size-url]: https://hub.docker.com/r/stevezzau/shortlist/tags
[stars-shield]: https://img.shields.io/github/stars/stevezau/shortlist.svg?style=for-the-badge&color=a06a00
[stars-url]: https://github.com/stevezau/shortlist/stargazers
[issues-shield]: https://img.shields.io/github/issues/stevezau/shortlist.svg?style=for-the-badge&labelColor=a06a00
[issues-url]: https://github.com/stevezau/shortlist/issues
[kofi-shield]: https://img.shields.io/badge/Buy%20me%20a%20coffee-FF5E5B?style=for-the-badge&logo=kofi&logoColor=white
[kofi-url]: https://ko-fi.com/stevezau
