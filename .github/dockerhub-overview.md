# Shortlist

Help everyone on your Plex server find something to watch.

Each person gets their own rows on their Plex Home screen, picked from your library using what they've
watched. People you share with don't see each other's rows. It is one Docker container and works without AI.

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

- Builds rows such as Picked for You, Because you watched, Watch it again and Popular on this server. Every pick is a
  title in your library, with a reason.
- Shows Halloween, Christmas and Valentine's Day rows for the season and hides them afterwards. Twenty other holidays,
  film days and spotlights are ready to add, or set your own dates.
- Makes a row from a sentence, like "slow-burn heist films under two hours", if you connect an AI.
- Finds a film for tonight that none of the people watching has seen. (`dev` until the next release)
- Lets people ask for a film by adding it to their Plex Watchlist. You approve it, and Radarr, Sonarr or Overseerr
  gets it. (`dev` until the next release)
- Emails each person a few titles they might like. (`dev` until the next release)
- Answers questions about your server, such as why someone got a title. (`dev` until the next release)
- Searches your library by title, person, genre or description. (`dev` until the next release)
- Shows you what people watched from their rows.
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
