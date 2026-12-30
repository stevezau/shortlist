---
title: "Exposing Shortlist to the internet"
description: "What to know before publishing Shortlist outside your network: TLS, proxies, assistant access, the API token, and what's in a backup."
heading: Putting it on the internet
updated: 2026-12-26
---

## Exposing Shortlist to the internet

Shortlist doesn't need to be reachable from outside your network. If you publish it, do the following.

### Use a reverse proxy with HTTPS

The session cookie is only marked `Secure` when the request arrives over TLS, and HSTS is only sent then
too. Over plain HTTP neither protects anything.

### Set FORWARDED_ALLOW_IPS

`FORWARDED_ALLOW_IPS` defaults to `*`, which trusts the `X-Forwarded-For` of whatever connects. That works
when your proxy is on another host, but the client IP Shortlist logs is then whatever the caller claims.
If you publish the container port directly, set it to your proxy's address.

### Login and API access

These answer without a login:

- the web app's own files
- the sign-in routes
- the setup routes, on a fresh install with no server linked and no saved or seeded secrets
- `/api/system/health`, which returns only `{"status": "ok"}`
- with [assistant access](#assistant-access) on, its OAuth routes under `/assistant/oauth/` (approving a
  connection still needs you) and its discovery routes under `/.well-known/`
- with `SHORTLIST_ENABLE_DOCS=1`, the API docs

With assistant access on, `/mcp` takes the assistant's own credential. Everything else requires the
owner's Plex account, or the one account connected through [single sign-on](single-sign-on.md), re-checked
on every request. Login is rate-limited. Repeated wrong API tokens get a `429` reply but are not locked
out: each one is still checked, and the random 32-character token is what keeps them out.

Only approve a Plex sign-in you started yourself. If you approve one from a link somebody sent you, they are signed
in to Shortlist as you.

If your proxy adds a login of its own, Shortlist still asks for one. It never trusts a username header from a proxy,
because anyone who can reach the container could send the same header.

A sign-in lasts 14 days and restarts when you open Shortlist. After 90 days it stops restarting, so you sign in
again within the next 14. **Sign out** clears the sign-in from that browser only.

To end every sign-in, for example after losing a laptop:

1. In Plex, remove the laptop under **Authorized Devices**. If you use single sign-on, sign it out at your provider
   too.
2. Delete `/config/session.secret` and restart the container. **Stop these emails** links in emails already sent stop
   working.
3. Sign in with Plex and open **Settings → System → Single sign-on**. If it shows a connected account, select
   **Disconnect**. If you never set up single sign-on yourself, someone else connected that account.
4. Regenerate the API token, or revoke it if you don't use it.
5. Reconnect your assistants. Restarting with a new secret disconnected them.
6. To use single sign-on again, check the provider address is yours, then connect your account.

The API token is owner-level access. Anything holding it can do anything you can, including deleting rows
and rewriting share filters. If it leaks, rotate it from Settings → System → API access. The old one
stops working immediately.

### Assistant access

Give each assistant its own connection, and never the owner API token. A Manage Shortlist connection
can start runs that may incur provider charges. At an `http://` address on your home network, each app's key is sent
without encryption. Hosted clients also need discovery and browser routes
through the proxy; see
[Connect an assistant](assistant-access.md#connect-a-hosted-assistant).

### URLs you enter

The server fetches URLs you enter, including private addresses, so your Plex, Tautulli, Radarr, Sonarr
and Ollama keep working. Shortlist refuses only cloud instance-metadata addresses (`169.254.169.254` and
similar).

### Backups

Backups in `/config/backups` are copies of the whole database, including your Plex token and the
pre-Shortlist share-filter snapshots that Uninstall reads. The token is encrypted with
`/config/secret.key`, which sits beside them, so treat all of `/config` like a password file.
