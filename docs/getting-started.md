---
title: Install Shortlist for Plex with Docker
description: Requirements, Docker install, first login and the setup wizard that connects your Plex server and builds each user's first personalized rows.
heading: Getting started
updated: 2026-12-02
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
- An AI provider: Claude, GPT or Gemini, or a local server you run yourself (Ollama, llama.cpp,
  LM Studio, vLLM, LocalAI). It adds a live web search for what to watch next,
  and can write [AI rows](guides/ai.md#an-ai-row) and draw [row posters](guides/rows/placement.md#row-posters).
- An [Exa](https://exa.ai) key, your own [SearXNG](https://docs.searxng.org) or
  [Keenable](https://keenable.ai) makes that web search work with any AI provider, including local ones
  with no internet access. Exa needs a free-tier signup, SearXNG is free and runs on your own hardware,
  and Keenable works without a key. See
  [the search backends compared](guides/ai.md#the-source-that-uses-ai).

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

Open `http://your-host:5959`. A fresh install goes straight into the wizard. Step 1 connects your Plex
account, which is also the sign-in and claims the instance. From then on Shortlist only opens for
that account.

<figure class="shot">
  <img src="{{ '/images/wizard.webp' | relative_url }}" width="1440" height="755"
       alt="The Shortlist setup wizard on its Welcome step, with a seven-segment progress bar and a Get started button">
  <figcaption>The wizard's Welcome step.</figcaption>
</figure>

> Set Shortlist up on your own network first. Until you sign in with Plex and link a server,
> anyone who can open the page could claim it, so don't put it on the public internet until you've
> finished the wizard.

The wizard has 7 steps:

1. **Welcome**: a short intro.
2. **Connect Plex**: sign in with a PIN, then pick your server. Shortlist checks your Plex version, Plex
   Pass and libraries, and reports whether each check passes.

   <img src="{{ '/images/wizard-connect.webp' | relative_url }}" width="1440" height="732"
        alt="The Connect Plex step after running checks: the discovered server with its reachable and unreachable addresses, and a checklist confirming the Plex version, Plex Pass and two libraries">

   Every address Plex advertises for your server is tried from where Shortlist runs, and the one that
   answered is preselected. You can type a different one under Advanced.

3. **Add a free TMDB key**: three short steps explain how to get it, then **Test key** unlocks **Next**.
   Tautulli sits in a closed optional section.
4. **Add an AI provider (optional)**: Claude, GPT, Gemini, a local server, or **None** (the default). Keys
   are stored encrypted and hidden once saved.
5. **Users**: everyone you share with, with a reason under anyone switched off.
6. **Name your row**: choose the row's name, how many titles it holds and its refresh cadence. Each
   row keeps its own schedule. A live preview shows the name as you type, and **Save & continue**
   saves the name and size.

   The name can be plain text, or use a placeholder that fills itself in per person, such as
   `{library_name}`, `{user}` or `{top_seed}`. See [Naming a row](guides/rows.md#naming-a-row) for what
   each one becomes.

7. **First run**: watch it build, person by person. Reloading resumes the same run. Results separate
   built, skipped and failed users. You can finish setup while the run continues, or skip building
   until later.

## Trying it safely

Two ways to preview it:

- Safe mode: start the container with `-e SHORTLIST_DRY_RUN=1`. Every run logs what it would
  change and writes nothing to Plex. Walk the whole flow and read the run activity, then remove the
  flag and recreate the container.
- One user first: on the Users page, disable everyone except a test account, run, then sign in as
  that account (not the owner, who sees every row) and confirm they see only their own row.

The first real run is the slowest: it builds every enabled user's rows and merges every account's share
filter. Later runs skip rows that haven't changed.

Share filters are saved before the first change, so **Uninstall** (Settings → System → Danger zone)
removes Shortlist's entries from each filter, keeps everything else, and reports any accounts it cannot change.

## What the server owner sees

You are in the user list too, so you can give yourself a row. Plex cannot hide collections from the
server owner. Your Home screen shows only your own rows, but the library's **Collections** tab shows
everyone's, and so does the Recommended shelf if you leave that on for a row. To avoid it, take the rows
off the Recommended shelf, or watch on a Plex Home user and keep the admin account for administration.
[The FAQ](faq.md#what-can-the-server-owner-see) has the details.

## Next steps

- Sign in as somebody who isn't you and confirm they see their row and only theirs. The owner account
  sees everybody's.
- Add another kind of row. There are twelve templates, including "Your requests", "From your watchlist" and the AI's
  "Describe a row". See [Rows and templates](guides/rows.md).
- Set how often rows change. Each row keeps its own schedule. See [Schedules](guides/schedules.md).
- Let Shortlist ask Radarr or Sonarr for titles your people want but you don't have. See
  [Requests](guides/requests.md).

If a row doesn't turn up, [Troubleshooting](guides/troubleshooting.md) lists the usual causes.
