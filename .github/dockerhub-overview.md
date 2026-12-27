# Shortlist

Shortlist gives each person on your Plex server their own recommendation rows, built from their own
watch history and hidden from everyone else. It runs as one Docker container, and an AI key is
optional. It runs nightly on a 40-user server.

[Website](https://shortlistapp.dev/) ·
[Source on GitHub](https://github.com/stevezau/shortlist) ·
[Report a bug](https://github.com/stevezau/shortlist/issues/new/choose)

The same image is on GHCR as `ghcr.io/stevezau/shortlist`, if you hit Docker Hub's pull limits.

Every other account is told to hide a person's row before that row reaches the Home screen.
[How it works](https://shortlistapp.dev/plex-per-user-collections/), and
[how the filters stay short](https://shortlistapp.dev/reference/concepts/#group-labels) on a big server.

## Quick start

```bash
docker run -d --name shortlist \
  -p 5959:5959 \
  -e PUID=1000 -e PGID=1000 -e TZ=Etc/UTC \
  -v /path/to/config:/config \
  stevezzau/shortlist:latest
```

Then open **http://your-host:5959** and follow the setup wizard. It connects your Plex account
and picks your server. Setup takes about ten minutes.

To try it without writing to Plex, add `-e SHORTLIST_DRY_RUN=1`.

### docker-compose

```yaml
services:
  shortlist:
    image: stevezzau/shortlist:latest
    container_name: shortlist
    restart: unless-stopped
    ports:
      - "5959:5959"
    environment:
      PUID: 1000
      PGID: 1000
      TZ: Etc/UTC
    volumes:
      - /path/to/config:/config
```

## Tags

| Tag      | What it is                                            |
| -------- | ----------------------------------------------------- |
| `latest` | The current stable release                            |
| `X.Y.Z`  | A specific release, pinned                            |
| `dev`    | The development build: newest code, less settled      |

Multi-arch: `linux/amd64` and `linux/arm64`.

## Features

- Every pick is a title in your library, with a reason. Ranking is computed in code, so no AI key is
  needed. An optional AI provider adds web search for current titles that TMDB and Trakt miss.
- Finds titles in your library that are like what someone watched, worked out on your own server.
- Row kinds: Picked for You, Because you watched, Watch it again, Popular on this server (shared),
  Seasonal, Your requests, From your watchlist, AI row, Weekly films, Movie night together and Titles to ask for. Each row has its own
  sources, size, libraries, schedule and audience.
- Seasonal rows follow the calendar: Halloween, Christmas, Valentine's Day, twenty ready-made
  holidays, film days and spotlights, or your own dates.
- Optional Radarr/Sonarr or Overseerr requests for strong picks that aren't in your library, with an
  approval inbox.
- A Your requests row shows what each person asked for once it is on Plex, until they watch it.
- Only collections Shortlist created are modified. Uninstall takes Shortlist's changes back out of your
  share filters.

## Configuration

Settings are in the web interface. Environment variables: `PUID`, `PGID`, `TZ`, `PORT`,
`APP_BASE_PATH`, `SHORTLIST_DRY_RUN` and `SHORTLIST_MCP_URL`.

Full list: [Reference](https://shortlistapp.dev/reference/).

## Requirements

- Plex Media Server **1.43.2.10687 or newer**, with a **Plex Pass** on the admin account
- A free [TMDB](https://www.themoviedb.org/) API key
- A volume mounted at `/config`

MIT licensed. Not affiliated with Plex Inc. Plex is a trademark of Plex, Inc.
