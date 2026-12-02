<div align="center">

[![Build][build-shield]][build-url]
[![Release][release-shield]][release-url]
[![Docker Pulls][docker-shield]][docker-url]
[![MIT License][license-shield]][license-url]
[![AI-Assisted][ai-shield]][ai-url]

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

Plex shows every account the same recommendations. Shortlist reads each person's watch history, picks
unwatched titles from your library, and puts them in rows on that person's Home screen: Picked for
You, Because you watched, Watch it again, seasonal rows and more. Each pick shows why it was chosen.

Rows rebuild on your schedule. Plex share filters keep each person's rows hidden from everyone else.

## What it supports

- **Plex:** Plex Media Server 1.43.2.10687 or newer, with Plex Pass on the admin account. Plex only.
- **Runs on:** Docker (amd64 and arm64) and Unraid. No native installer.
- **Required:** a free TMDB API key.
- **AI (optional):** Claude, GPT, Gemini, or a local model through Ollama or LM Studio.
- **Web search for AI (optional):** your provider's own search, Exa, SearXNG or Keenable.
- **Requests (optional):** Radarr, Sonarr, Overseerr and Jellyseerr.
- **More sources (optional):** Trakt and MDBList for candidates, Tautulli for display names.
- **Works alongside:** Kometa and Agregarr.

## What it looks like

| Add a row                                         | Rows                                    |
| ------------------------------------------------- | --------------------------------------- |
| ![The Add a row page](docs/images/templates.webp) | ![The rows page](docs/images/rows.webp) |

| A person's picks                                          | A run                                                                 |
| --------------------------------------------------------- | --------------------------------------------------------------------- |
| ![A person's picks and why](docs/images/user-detail.webp) | ![A finished run and the picks it built](docs/images/run-detail.webp) |

<sub>Screenshots are from a test library.</sub>

## Features

- Every pick is a title in your library, ranked in code. No AI key needed.
- Six row kinds and eleven templates. Each row has its own sources, size, libraries, audience and
  schedule (nightly, weekly, monthly or never).
- Seasonal rows for Halloween, Christmas, Valentine's Day, twenty ready-made holidays, film days and
  spotlights, or your own dates. Hidden between seasons.
- AI web search finds new titles that TMDB and Trakt miss.
  [How it works](https://shortlistapp.dev/guides/ai/#the-source-that-uses-ai)
- AI rows: describe a row ("slow-burn heist films"), approve the list the AI writes, and nightly runs
  fill it per person with no further AI calls. Explore rows get a fresh theme every few days.
- Place each row on Home, the library's Recommended shelf, or both.
- Row posters: upload your own or generate one with your AI key.
- Block a title from shaping someone's picks. It stays in their Plex history.
- Requests: send picks you don't have to Radarr, Sonarr or Overseerr. Off by default. The top few
  send each night; the rest wait in an inbox for your approval.
- A Your requests row shows each person what they asked for once it's on Plex.
- The dashboard shows what people watched from their rows, per person and per row.
- Safe mode (`SHORTLIST_DRY_RUN=1`) makes every run a dry run: it shows what would change and writes
  nothing to Plex.
- Optional MCP access lets an AI assistant view or manage Shortlist, with sensitive changes approved
  in the browser. Runs it starts can cost money with paid providers.
  [Guide](https://shortlistapp.dev/guides/assistant-access/)

## Privacy and safety

- Each row carries a label, and every other account's share filter hides that label. A row is shown
  on Home only after those filters are in place.
  [How it works](https://shortlistapp.dev/plex-per-user-collections/)
- Plex can't hide rows from the server owner. The owner sees every row in each library's Collections
  tab and Recommended shelf, though not on their own Home screen.
- Shortlist adds to each account's existing share filter and leaves the rest alone. It saves the
  original filters first, and uninstall restores them.
- It only changes collections it created (labelled `shortlist_*`). Kometa collections and your own are
  left alone.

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
