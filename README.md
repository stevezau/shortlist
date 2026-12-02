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
    Gives each person on your Plex server their own recommendation rows, built from their own watch
    history and hidden from everyone else.
    <br />
    Runs as one Docker container. An AI key is optional.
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

<sub>A Picked for You row on Plex, from the maintainer's server. Four watched ticks are painted out.</sub>

## What it does

Plex's recommendation rows are the same for every account. For each person, Shortlist reads their Plex
watch history, picks titles from your library they haven't seen, gives a reason for each, and puts
them in rows on that person's Home screen: Picked for You, Because you watched, Watch it again,
seasonal picks and more. Rows rebuild on a schedule you set.

It runs nightly on the maintainer's own 40-user server.

Each row is labelled, every other account's Plex share filter is told to hide that label, and only
then is the row shown on Home. [How it works](https://shortlistapp.dev/plex-per-user-collections/).

Requirements:

- Plex Media Server 1.43.2.10687 or newer, with Plex Pass on the admin account. Label hiding on Home
  and Recommended works from PMS 1.43.1 and on Related rows from 1.43.2.
- Plex only. The privacy model uses Plex share filters.
- Docker only. There is no native installer.
- The server owner can see every row in the library's Collections tab. Plex keeps them off the
  owner's own Home screen.

## What it looks like

| Add a row                                         | Rows                                    |
| ------------------------------------------------- | --------------------------------------- |
| ![The Add a row page](docs/images/templates.webp) | ![The rows page](docs/images/rows.webp) |

| A person's picks                                        | A run                                                                 |
| ------------------------------------------------------- | --------------------------------------------------------------------- |
| ![A person's picks and why](docs/images/user-detail.webp) | ![A finished run and the picks it built](docs/images/run-detail.webp) |

<sub>Screenshots are from a test library.</sub>

## Features

- Every pick is a title in your library. Ranking and reasons are computed in code, so no AI key is needed.
- Optional AI web search finds current titles that TMDB and Trakt miss. It works with Claude, GPT,
  Gemini or a local model, and runs inside Shortlist, so the model needs no internet access. It uses your
  provider's own web search, an [Exa](https://exa.ai) key, your own SearXNG or
  [Keenable](https://keenable.ai) (no key needed).
  [How it works](https://shortlistapp.dev/guides/ai/#the-source-that-uses-ai)
- Describe a row in words ("slow-burn heist films"). The AI writes the theme once, you approve it, and
  nightly runs fill each person's row from it without AI.
- Explore rows give each person a fresh AI theme every few days, written a day early so you can edit it.
- A show counts once however many episodes were watched.
- Six row kinds and eleven templates. Each row has its own sources, size, libraries, schedule and
  audience.
- Rows rebuild nightly, weekly, monthly or never.
- Seasonal rows follow the calendar: Halloween, Christmas, Valentine's Day, twenty ready-made
  holidays, film days and spotlights, or your own dates. They are hidden between seasons.
- Block a title from shaping someone's picks, from a run's How we picked page. It stays in their Plex
  history.
- Choose where each row appears: Home, the library's Recommended tab, or both.
- Row posters: upload artwork or generate it from text with your AI key.
- Optional: send picks that aren't in your library to Radarr/Sonarr or Overseerr/Jellyseerr. Off by
  default. The top few send automatically each night, and the rest wait in a Requests inbox for approval.
  Genres and TMDB tags you choose never send automatically.
- A Your requests row shows what a person asked for in Overseerr (or tagged with their name in
  Radarr/Sonarr) once it is on Plex, until they watch it.
- The dashboard compares what was delivered with what people watched, per person and per row, and
  separates started from finished. See the [interface guide](https://shortlistapp.dev/guides/interface/).
- Set `SHORTLIST_DRY_RUN=1` to see what Shortlist would do without writing to Plex.
- Packaging: one container, a `/config` volume, amd64 and arm64 images on GHCR, a healthcheck and an
  Unraid template.
- Optional MCP access lets an AI assistant view or manage Shortlist
  ([guide](docs/guides/assistant-access.md)). Each connection is View only or Manage Shortlist, and
  sensitive changes need approval in the browser. Runs an assistant starts use your configured services
  and can cost money with paid providers.

## Working with other tools

- Shortlist only changes collections with its own `shortlist_*` label. Kometa's collections and your
  hand-made ones are skipped.
- Every row also carries a `shortlist` label, so a tool that orders the same shelf (Agregarr's Exclude
  from Ordering) can skip all of them. You can also turn off Shortlist's own ordering.
- Shortlist adds its hide rules to each account's existing share filter and leaves the rest alone. The
  originals are snapshotted before the first change, and uninstall restores them.
- Optional integrations: Tautulli (display names), Radarr/Sonarr/Overseerr (missing titles), Trakt and
  MDBList (candidates). Only Plex and a free TMDB key are required.

## Quick start

You need:

- Somewhere to run a Docker container. It can be a different machine from Plex, if it can reach it.
- Plex Media Server 1.43.2.10687 or newer, with Plex Pass on the admin account.
- A free TMDB API key.

Optional: Tautulli, an AI provider key. Details in
[Getting started](https://shortlistapp.dev/getting-started/).

Save this as `docker-compose.yml`:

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

Run `docker compose up -d`, then open http://your-host:5959 and follow the setup wizard. It connects
your Plex account and picks your server. Setup takes about ten minutes. A single `docker run` command
and the Docker Hub image are in
[Other ways to install](https://shortlistapp.dev/getting-started/#other-ways-to-install).

To try it without touching your server first, add `SHORTLIST_DRY_RUN=1` under `environment:`.

`:latest` is the stable release; `:dev` (`ghcr.io/stevezau/shortlist:dev`) is the development build.
Back up `/config` before switching, and don't downgrade a migrated database in place.

## Documentation

- [Getting started](https://shortlistapp.dev/getting-started/): install, wizard, first run
- [Guides](https://shortlistapp.dev/guides/): rows, schedules, requests, AI cost, troubleshooting
- [Reference](https://shortlistapp.dev/reference/): settings, API, env vars
- [FAQ](https://shortlistapp.dev/faq/): privacy model, Kometa, uninstall
- [Per-user collections](https://shortlistapp.dev/plex-per-user-collections/): how Plex hides a row from some accounts
- [Tools compared](https://shortlistapp.dev/plex-recommendation-tools/): Shortlist, Immaculaterr, Curatarr, Diskovarr, Kometa and others

## Support the project

Shortlist is MIT-licensed. Star the repo on [GitHub](https://github.com/stevezau/shortlist), or
support it on [Ko-fi](https://ko-fi.com/stevezau) (no account needed).

## Get help

- Something broken: open the Have an issue? page in Shortlist. It runs read-only checks and opens a
  pre-filled issue with a secrets-free diagnostic.
- Questions: [GitHub Discussions Q&A](https://github.com/stevezau/shortlist/discussions/categories/q-a).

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
