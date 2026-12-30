<div align="center">

[![Release][release-shield]][release-url]
[![Docker Pulls][docker-shield]][docker-url]
[![Stargazers][stars-shield]][stars-url]
[![MIT License][license-shield]][license-url]
[![AI-Assisted][ai-shield]][ai-url]

</div>

<div align="center">
  <img src="docs/assets/img/logo.svg" alt="" width="110" height="110">

  <h1 align="center">Shortlist</h1>

  <p align="center">
    <strong>Help everyone on your Plex server find something to watch.</strong>
    <br />
    <br />
    Each person gets their own rows on their Plex Home screen, picked from your library using what
    they've watched. People you share with don't see each other's rows.
    <br />
    <br />
    Free, self-hosted, one Docker container. Works without AI.
    <br />
    <br />
    <a href="#quick-start">Quick start</a>
    &middot;
    <a href="https://shortlistapp.dev/">Website</a>
    &middot;
    <a href="https://github.com/stevezau/shortlist/discussions/categories/q-a">Ask a question</a>
  </p>
</div>

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/two-homes-still.webp">
  <img src="docs/images/two-homes.webp" width="100%" alt="Sarah's Home screen in Plex, then Mike's on the same server. Each has different rows, picked for that person.">
</picture>

<sub>Sarah and Mike use the same server. Pictures here are from a test library.</sub>

## What it does

- Builds rows such as Picked for You, Because you watched _Heat_, and Watch it again. Christmas and Halloween
  rows [appear for the season](https://shortlistapp.dev/guides/rows/seasonal/) and hide afterwards.
- Makes a [row from a sentence](https://shortlistapp.dev/guides/ai/#an-ai-row), like "slow-burn heist films under two
  hours", if you connect an AI.
- Finds a film for tonight. [Pick who's watching](https://shortlistapp.dev/guides/rows/#movie-night-together) and it
  lists films none of them has seen.
- Lets people ask for a film by [adding it to their Plex Watchlist](https://shortlistapp.dev/plex-watchlist-requests/).
  You approve it, and Radarr, Sonarr or Overseerr gets it.
- [Emails each person](https://shortlistapp.dev/guides/requests/#email-people-their-picks) a few titles they might like,
  on the day you choose.
- [Answers questions about your server](https://shortlistapp.dev/guides/ai/#ask-shortlist), such as "why did Sarah get
  Whiplash?"
- [Searches your library](https://shortlistapp.dev/guides/title-sources/#search-your-library) by title, person, genre
  or description, such as "films like The Matrix but not Inception".
- Shows you what people watched from their rows.
- Lets an AI app such as Claude Code or Codex [manage it over
  MCP](https://shortlistapp.dev/guides/assistant-access/), with sensitive changes approved by you.

Movie night, AI rows that make new lists, Watchlist requests, the email, questions about your server, the library search,
and signing in with OpenRouter or an AI plan come with the next release. Until then they are in the
[`:dev` image](https://shortlistapp.dev/getting-started/#release-channels).

<img src="docs/images/movie-night.webp" alt="The Movie night page: two people picked, a box for the mood, and twelve films neither of them has seen" width="100%">

<sub>Movie night: two people, and films neither has seen.</sub>

<img src="docs/images/ask-shortlist.webp" alt="The Ask Shortlist panel beside sarah's picks. Asked why sarah got Whiplash, it answers that the film is in her Picked for You row because she watched GoodFellas." width="100%">

<sub>Ask Shortlist, with an AI connected.</sub>

<img src="docs/images/readme-picks.webp" alt="A person's picks, each with the reason it was chosen" width="100%">

<sub>Each person's picks, with the reason for each.</sub>

<img src="docs/images/readme-add-row.webp" alt="The Add a row page" width="100%">

<sub>Pick a kind of row and see who gets it.</sub>

## Before you install

- You need Docker, Plex Media Server 1.43.2.10687 or newer, Plex Pass on the server owner's account and a free TMDB
  API key.
- On Windows it [runs in Docker Desktop](https://shortlistapp.dev/getting-started/#install-on-windows). There is no
  Windows installer.
- Plex can't hide anything from the server owner. You see everyone's rows in each library's Collections tab and
  Recommended shelf, but not on your own Home screen.
- It works with Plex only, not Jellyfin or Emby.
- You can connect Claude, GPT or Gemini with an API key, a plan you already have such as ChatGPT or Claude, OpenRouter,
  or a model on your own server (Ollama, LM Studio).
  [What works without one, and what each costs](https://shortlistapp.dev/guides/ai/).
- It runs next to Kometa and Agregarr. [Everything it works with](https://shortlistapp.dev/integrations/).

## Privacy and safety

- Every other account is told to hide a person's row before that row reaches the Home screen.
  [How it works](https://shortlistapp.dev/plex-per-user-collections/), and
  [how the filters stay short](https://shortlistapp.dev/reference/concepts/#group-labels) on a big server.
- Plex won't hide rows from an account with a Younger Kid, Older Kid or Teen profile, so that account can see
  other people's rows.
- Shortlist adds to each account's existing share filter and leaves the rest alone. It saves the
  original filters first, and uninstall takes Shortlist's changes back out.
- Safe mode shows what a run would change and writes nothing to Plex.
- It only changes collections it created (labelled `shortlist_*`), so Kometa collections and your own
  stay as they are.

## Quick start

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

<!-- The amber #a06a00 is the brand colour darkened so the badges' white text passes WCAG AA. -->

[release-shield]: https://img.shields.io/github/v/release/stevezau/shortlist?style=for-the-badge&label=release&color=a06a00
[release-url]: https://github.com/stevezau/shortlist/releases
[docker-shield]: https://img.shields.io/docker/pulls/stevezzau/shortlist?style=for-the-badge&color=a06a00
[docker-url]: https://hub.docker.com/r/stevezzau/shortlist
[license-shield]: https://img.shields.io/github/license/stevezau/shortlist.svg?style=for-the-badge&color=a06a00
[license-url]: https://github.com/stevezau/shortlist/blob/master/LICENSE
[ai-shield]: https://img.shields.io/badge/AI--Assisted-Claude%20Code-8A2BE2?style=for-the-badge&logo=anthropic&logoColor=white
[ai-url]: https://claude.com/claude-code
[stars-shield]: https://img.shields.io/github/stars/stevezau/shortlist.svg?style=for-the-badge&color=a06a00
[stars-url]: https://github.com/stevezau/shortlist/stargazers
