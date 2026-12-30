---
title: Install Shortlist for Plex with Docker
description: Requirements, Docker install, first login and the setup wizard that connects your Plex server and builds each user's first personalized rows.
heading: Getting started
updated: 2026-12-29
---

## Requirements

- Somewhere to run a Docker container: Linux, Windows, macOS, a NAS or anything else that runs Docker.
  It can be a different machine from Plex if it can reach your Plex server over the network.
- Plex Media Server 1.43.2.10687 or newer. Older versions ignore the rule that hides each row, so a
  private row can show to other people. The wizard checks your version.
- Plex Pass on the server owner's account.
- A free TMDB API key (themoviedb.org → Settings → API).

### Optional extras

- Tautulli improves the names people are shown by. Watch history comes from Plex either way.
- An AI: a sign-in to your [AI plan](guides/ai.md#use-an-ai-plan) or OpenRouter, a Claude, OpenAI or Gemini API key,
  or a server you run yourself (Ollama, llama.cpp, LM Studio, vLLM, LocalAI). Any of these can write
  [AI rows](guides/ai.md#an-ai-row). A Claude or OpenAI key can also search the web by itself. The others need Exa,
  SearXNG or Keenable to search. An OpenAI or Gemini key also draws
  [row posters](guides/rows/placement.md#row-posters).
- [Exa](https://exa.ai) (free-tier signup), your own [SearXNG](https://docs.searxng.org) or
  [Keenable](https://keenable.ai) (no key needed) lets that web search work with any AI provider, including
  local ones. See [the search backends compared](guides/ai.md#the-source-that-uses-ai).

## Release channels

The commands below install the current release (the `:latest` image tag).

The `:dev` tag follows the development branch and can include changes that are not released yet. To
choose it, replace `:latest` with `:dev` in your image configuration and recreate the
container. Back up `/config` before changing channels. To return to an older version, follow
[Go back to an older version](guides/troubleshooting.md#go-back-to-an-older-version).

## Install (Docker)

{% include install.html %}

Add `SHORTLIST_DRY_RUN=1` under `environment:` to see every change it would make while writing
nothing to Plex (see [Trying it safely](#trying-it-safely)).

## Install on Windows

Shortlist has no Windows installer. It runs in Docker Desktop, which is
[free for personal use](https://docs.docker.com/subscription/desktop-license/).

1. [Install Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) and start it. That page lists
   the Windows versions it supports. It needs 8 GB of memory.
2. Make a folder for Shortlist, such as `C:\shortlist`, and save the `docker-compose.yml` above in it.
3. Open a terminal in that folder and run `docker compose up -d`.
4. Open `http://localhost:5959` and follow the wizard. If Plex is on the same PC and the wizard can't reach it, type
   `http://host.docker.internal:32400` as the **Server address**
   ([more on this](guides/troubleshooting.md#shortlist-cant-reach-plex)).
5. In Docker Desktop, open **Settings → General** and turn on **Start Docker Desktop when you sign in to your computer**.
   It is off at first, and Shortlist stops when Docker Desktop does.

After a restart, Shortlist starts again once someone signs in to Windows.

## Other ways to install

With one `docker run` command instead of a compose file:

{% include install.html variant="run" %}

From Docker Hub: the same image and tags are on Docker Hub as `stevezzau/shortlist` (two z's).
GHCR is the default here because it has no anonymous pull limits.

With optional settings: the repository's
[`docker-compose.example.yml`](https://github.com/stevezau/shortlist/blob/master/docker-compose.example.yml)
is a longer version of the same file, with the optional one-time settings (Plex URL and token, Tautulli,
TMDB key) written in as comments. The wizard can take all of them instead.

## The setup wizard

Open `http://your-host:5959`. A fresh install goes straight into the wizard. Signing in with your Plex
account claims the instance: from then on Shortlist only opens for that account.

<figure class="shot">
  <img src="{{ '/images/wizard.webp' | relative_url }}" width="1440" height="612"
       alt="The Shortlist setup wizard on its Welcome step, showing an example row, what you need and a Get started button">
  <figcaption>The wizard's Welcome step.</figcaption>
</figure>

> Set Shortlist up on your own network first. Until you sign in with Plex and link a server,
> anyone who can open the page could claim it, so don't put it on the public internet until you've
> finished the wizard.

The wizard has 7 steps:

1. **Welcome**: a short intro.
2. **Connect Plex**: sign in with a PIN, then pick your server. Shortlist checks your Plex version, Plex
   Pass and libraries, and reports whether each check passes.

   <img src="{{ '/images/wizard-connect.webp' | relative_url }}" width="1440" height="709"
        alt="The Connect Plex step after running checks: the discovered server with its reachable and unreachable addresses, and a checklist confirming the Plex version, Plex Pass and two libraries">

   Shortlist preselects an address that answered. You can type a different one under **Server address**.

3. **Add a free TMDB key**: follow the three steps, then **Test key** unlocks **Next**. Tautulli is in a
   closed optional section.
4. **Connect an AI (optional)**: it starts on **API key**. Pick one, or **No AI for now**.
   - **API key**: Claude, OpenAI or Gemini.
   - **OpenRouter**: [sign in](guides/ai.md#openrouter), billed by use.
   - **AI plan**: [sign in](guides/ai.md#use-an-ai-plan) with ChatGPT, Claude or GitHub Copilot, no key.
   - **Your own server**: Ollama, LM Studio, vLLM and others, by address.

   Keys are stored encrypted. **Ask Shortlist** and rows you describe in your own words need one of these.
5. **Users**: everyone you share with, with a reason under anyone switched off.
6. **Choose your rows**: say who uses your server, what they would like to find and whose posters the rows
   get. Press **Use the suggested rows** (**Use these rows** once you change something), or **Show me real
   titles** to look first. Picked for You's name and size are under **Name and size of Picked for You**. See
   [Choose your rows](guides/rows.md#choose-your-rows).

7. **First run**: press **Build my rows** and watch each person's row build. You can continue while it
   runs, or **Skip for now**. Once you finish setup, rows update every night at 3:30 AM server time. You can
   change that on the **Rows** page.

   When the run is over, **Good things to do next** links to your rows, requests, an AI if you have none, and
   [connecting an AI app](guides/assistant-access.md) that manages Shortlist for you.
   The Dashboard keeps a longer list under [**Get more from Shortlist**](guides/interface.md#dashboard).

## Trying it safely

Two ways to preview it:

- Safe mode: start the container with `-e SHORTLIST_DRY_RUN=1`. Every run logs what it would
  change and writes nothing to Plex. Walk the whole flow and read the run activity, then remove the
  flag and recreate the container.
- One user first: on the Users page, disable everyone except a test account, run, then sign in as
  that account (not the owner, who sees every row) and confirm they see only their own row.

The first real run is the slowest. Later runs skip rows that haven't changed.

Share filters are saved before the first change, so **Uninstall** (Settings → System → Danger zone)
removes Shortlist's entries from each filter, keeps everything else, and reports any accounts it cannot change.

## What the server owner sees

You can give yourself a row too. Plex cannot hide collections from the server owner: your Home screen
shows only your own rows, but the library's **Collections** tab shows everyone's, and so does the
Recommended shelf if a row is shown there. To avoid it, take the rows off the Recommended shelf, or watch
on a Plex Home user. See [the FAQ](faq.md#what-can-the-server-owner-see).

## Next steps

- Sign in as somebody who isn't you and confirm they see their row and only theirs.
- Add another kind of row. See [Rows and templates](guides/rows.md).
- Set when each row runs. See [Schedules](guides/schedules.md).
- Let Shortlist ask Radarr or Sonarr for titles your people want but you don't have. See
  [Requests](guides/requests.md).

If a row doesn't turn up, [Troubleshooting](guides/troubleshooting.md) lists the usual causes.
