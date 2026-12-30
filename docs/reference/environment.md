---
title: "Reference: environment variables and files"
description: The container's environment variables and which are live or one-time seeds, serving Shortlist from a subpath behind a reverse proxy, and the files it keeps under /config.
heading: Environment and files
updated: 2026-12-26
---

Everything else is set in the app and stored in its database; see the
[Settings reference](settings.md).

## Environment variables (container)

| Variable | Default | Live or seed |
| --- | --- | --- |
| `PORT` | `5959` | live |
| `TZ` | `Etc/UTC` | live |
| `PUID` / `PGID` | `1000` | live |
| `SHORTLIST_CONFIG` | `/config` | live |
| `FORWARDED_ALLOW_IPS` | `*` | live. Which proxy addresses may set the client's address. See [Set FORWARDED_ALLOW_IPS](../guides/security.md#set-forwarded_allow_ips) |
| `SSL_CERT_FILE` | unset | live. A certificate file for a private certificate authority. See [single sign-on troubleshooting](../guides/single-sign-on.md#troubleshooting) |
| `PLEX_URL`, `PLEX_TOKEN`, `TAUTULLI_URL`, `TAUTULLI_APIKEY`, `TMDB_APIKEY` | none | seed once: copied into settings on first boot, ignored afterwards. `PLEX_TOKEN` is also read if `secret.key` is lost before a server is linked, to confirm who may sign in |
| `LOG_LEVEL` | `DEBUG` | seed once: initial value for the `log.level` setting. Change it live in Settings, System |
| `SHORTLIST_MODEL_DIR` | `/app/model` in the image | live. The folder holding the model for [Similar titles in your library](../guides/title-sources.md#from-your-library). A source checkout uses `.model`, filled by `python scripts/fetch_model.py` |
| `SHORTLIST_DRY_RUN` | unset | live. When set (`1` or `true`), every run is a dry run: the app logs the would-be changes and writes nothing to Plex or plex.tv, even from a manual **Run now**. **Send** on the Requests page asks Radarr, Sonarr and Overseerr for nothing. This is safe mode, for a demo or test instance pointed at a real server |
| `SHORTLIST_ENABLE_DOCS` | unset | live. When set (`1`), serves the API docs at `/api/docs` and `/api/openapi.json` |
| `SHORTLIST_MCP_URL` | unset | live. Sets the address AI assistants use, including `APP_BASE_PATH` and the final `/mcp`, for example `https://media.example.com/shortlist/mcp`. While set, it replaces the address in Settings. Requires HTTPS outside your home network. Read at startup. See [Connect an assistant](../guides/assistant-access.md#set-it-on-the-container) |
| `APP_BASE_PATH` | `/` | live. Serves the app from a subpath behind a reverse proxy, for example `/shortlist` or `/shortlist/`. Read at startup. The proxy forwards the prefix. See [Serving from a subpath](#serving-from-a-subpath) |

`GIT_SHA` and `GIT_BRANCH` are build arguments baked into the image so the version check can tell which commit it is running. There is nothing to configure.

### Processor

[Similar titles in your library](../guides/title-sources.md#from-your-library) needs an x86-64-v2 processor (roughly 2009
or later) or arm64. On an older one your titles can't be read: **Where picks come from** says so, and everything else works.

### Serving from a subpath

Set `APP_BASE_PATH` and forward the prefix to the container.

In the compose file from [Getting started](../getting-started.md#install-docker), add it under
`environment:`:

```yaml
    environment:
      - APP_BASE_PATH=/shortlist
```

Traefik (router and service only):

```yaml
http:
  routers:
    shortlist:
      rule: "Host(`media.example.com`) && PathPrefix(`/shortlist`)"
      service: shortlist
  services:
    shortlist:
      loadBalancer:
        servers:
          - url: "http://shortlist:5959/"
```

nginx. Leave the trailing slash off `proxy_pass` so the
prefix is forwarded:

```nginx
location = /shortlist {
    return 308 /shortlist/;
}

location ^~ /shortlist/ {
    proxy_pass http://shortlist:5959;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

A proxy that strips the prefix still works.

Test through the proxy, at `https://host/shortlist/`. A blank page at the container's own port, or at any URL without the prefix, is
expected. If the page is blank through the proxy, check the startup log: it states the base path in use
and warns if `APP_BASE_PATH` held something it could not use (a query, a fragment, a space, an escaped
or relative path). In that case Shortlist ignores it and serves from the root.

When assistant access is enabled under a base path, MCP clients also request origin-root discovery
URLs. The exact two paths and proxy requirements are listed under
[Reverse proxy routes](../guides/assistant-access.md#reverse-proxy-routes).

### Client-side stdio bridge variables

These belong to the client process that launches `shortlist-mcp-stdio`; they are not alternative
server settings:

| Variable                       | Meaning                                                                                  |
| ------------------------------ | ---------------------------------------------------------------------------------------- |
| `SHORTLIST_MCP_URL`            | The `/mcp` address shown on the **AI assistants** page                                   |
| `SHORTLIST_MCP_CREDENTIAL`     | A `shla_` key copied once from **AI assistants**; treat as a secret |

The bridge never accepts a credential in the URL or as a command argument.

## Files under /config

`shortlist.db` (SQLite: settings, users, runs, share-filter snapshots) · `library.db` (a searchable copy of your
libraries' titles and what they are about; safe to delete, the next run rebuilds it) · `secret.key` (encryption key, mode 600) ·
`session.secret` · `client.id` (this install's Plex client identifier) · `backups/` (database backups) · `logs/`.
