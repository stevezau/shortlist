---
title: Best Plex recommendation tools in 2026, compared
heading: Best Plex recommendation tools in 2026, compared
description: What each tool does, and which ones give every Plex user their own private recommendations.
redirect_from:
  - /kometa-per-user-recommendations/
# Re-checking this page against the projects it names? Change this date. Every tool fact on the page,
# the release dates in the table included, is meant to be true as of it. A claim a project's README
# does not make is "Unknown" in the table and left out of the prose. Shortlist's own release cell comes from
# _config.yml.
facts_checked: 2026-12-29
updated: 2026-12-29
toc: false
---

<section class="answer full" aria-labelledby="short-answer">
<div class="answer__head">
<h2 id="short-answer">Short answer</h2>
<span class="answer__date">As of <time datetime="{{ page.facts_checked | date: '%Y-%m-%d' }}">{{ page.facts_checked | date: "%-d %B %Y" }}</time></span>
</div>
<ul class="verdicts">
<li class="verdicts__ours"><span class="verdicts__tool"><a href="#shortlist">Shortlist</a></span><span class="verdicts__need">For private per-user rows: each person gets their own rows on their Home screen, and the other people you share with don&rsquo;t see them.</span></li>
<li><span class="verdicts__tool"><a href="#immaculaterr">Immaculaterr</a></span><span class="verdicts__need">For the richest set of automatic collections, reacting in real time, when it doesn&rsquo;t matter who sees whose row.</span></li>
<li><span class="verdicts__tool"><a href="#curatarr">Curatarr</a></span><span class="verdicts__need">For per-user collections without Docker: standalone binaries for Windows, macOS and Linux.</span></li>
<li><span class="verdicts__tool"><a href="#suggestarr">SuggestArr</a></span><span class="verdicts__need">For getting new content: it requests titles like what you watched through Seerr, or Radarr and Sonarr.</span></li>
<li><span class="verdicts__tool"><a href="#kometa">Kometa</a></span><span class="verdicts__need">For organising the library you already have: rule-built collections, artwork and metadata.</span></li>
<li><span class="verdicts__tool"><a href="#diskovarr">Diskovarr</a></span><span class="verdicts__need">For a separate discovery app your users sign into, on Plex or Jellyfin, with requests built in.</span></li>
<li><span class="verdicts__tool"><a href="#conjurr">Conjurr</a></span><span class="verdicts__need">For AI suggestions per user from Tautulli history, on a web page or in a newsletter. Needs a key for Gemini, Mistral or OpenRouter.</span></li>
<li><span class="verdicts__tool"><a href="#nextt">Nextt</a></span><span class="verdicts__need">For a what-to-watch dashboard built from your star ratings, on Plex or Jellyfin, with no AI.</span></li>
<li><span class="verdicts__tool"><a href="#playlisterr">playlisterr</a></span><span class="verdicts__need">For private picks without Plex Pass: a playlist for each person, chosen by an AI model you connect.</span></li>
</ul>
<p class="answer__disclosure"><strong>Disclosure:</strong> Shortlist is my project, so read its row with that in mind. I&rsquo;ve tried to be accurate about everything else and to say plainly where another tool is the better pick.</p>
</section>

Some tools add content and some organise it. Some give you a page to open and choose from. Others put different titles in
front of each person inside Plex, as a row or a playlist.

## The comparison

<div class="table-scroll compare full">
<table>
<thead>
<tr>
<th scope="col">Tool</th>
<th scope="col">Per-user rows</th>
<th scope="col">Private (hidden from other users)</th>
<th scope="col">Promotes to Home</th>
<th scope="col">AI optional</th>
<th scope="col">Maintained (last release)</th>
<th scope="col">Pick it if</th>
</tr>
</thead>
<tbody>
<tr class="compare__ours">
<td><a href="#shortlist">Shortlist</a></td>
<td><span class="yes">Yes</span></td>
<td><span class="yes">Yes</span><span class="q">hidden with Plex labels before the row is shown</span></td>
<td><span class="yes">Yes</span><span class="q">only after the hiding is in place</span></td>
<td><span class="yes">Yes</span><span class="q">built-in picker needs no key</span></td>
<td><span class="yes">Yes</span><span class="q">v{{ site.stable_version }}, {{ site.stable_released | date: "%-d %b %Y" }}</span></td>
<td class="compare__pick">each person should get rows the others don&rsquo;t see</td>
</tr>
<tr>
<td><a href="#immaculaterr">Immaculaterr</a></td>
<td><span class="yes">Yes</span></td>
<td><span class="no">No</span><span class="q">not claimed</span></td>
<td><span class="yes">Yes</span><span class="q">shared users&rsquo; rows go on the Home screen of everyone you share with</span></td>
<td><span class="yes">Yes</span><span class="q">OpenAI is an optional helper</span></td>
<td><span class="yes">Yes</span><span class="q">v1.7.10, 4 Sep 2026</span></td>
<td class="compare__pick">you want the most automatic collections and don&rsquo;t mind who sees them</td>
</tr>
<tr>
<td><a href="#curatarr">Curatarr</a></td>
<td><span class="yes">Yes</span></td>
<td><span class="yes">Yes</span><span class="q">hidden with Plex labels</span></td>
<td><span class="no">No</span><span class="q">you pin them yourself</span></td>
<td><span class="yes">Yes</span><span class="q">scoring, no AI</span></td>
<td><span class="yes">Yes</span><span class="q">v2.23.0, 8 Dec 2026</span></td>
<td class="compare__pick">you want per-user collections without running Docker</td>
</tr>
<tr>
<td><a href="#diskovarr">Diskovarr</a></td>
<td><span class="partial">Partial</span><span class="q">per-user carousels inside its own app</span></td>
<td><span class="no">No</span><span class="q">not claimed for its Plex collections</span></td>
<td><span class="yes">Yes</span><span class="q">its list collections, set per collection</span></td>
<td><span class="yes">Yes</span><span class="q">scoring, no AI</span></td>
<td><span class="yes">Yes</span><span class="q">v3.4.13, 27 Dec 2026</span></td>
<td class="compare__pick">your users will sign into a separate discovery app</td>
</tr>
<tr>
<td><a href="#conjurr">Conjurr</a></td>
<td><span class="partial">Partial</span><span class="q">per-user lists on its own web page, not Plex rows</span></td>
<td><span class="no">No</span><span class="q">user mode asks only for a Plex email or username</span></td>
<td><span class="no">No</span><span class="q">writes nothing to Plex</span></td>
<td><span class="no">No</span><span class="q">needs a Gemini, Mistral or OpenRouter key</span></td>
<td><span class="yes">Yes</span><span class="q">v4.1.0, 2 Oct 2025; commits since</span></td>
<td class="compare__pick">you run Tautulli and want AI picks per user, or for a newsletter</td>
</tr>
<tr>
<td><a href="#nextt">Nextt</a></td>
<td><span class="no">No</span><span class="q">one profile per install</span></td>
<td><span class="no">No</span></td>
<td><span class="no">No</span><span class="q">a dashboard; writes nothing to Plex</span></td>
<td><span class="yes">Yes</span><span class="q">no AI at all</span></td>
<td><span class="no">No</span><span class="q">no releases; last commit Aug 2025</span></td>
<td class="compare__pick">you want a dashboard of picks from your ratings, Plex or Jellyfin</td>
</tr>
<tr>
<td><a href="#seekandwatch">SeekAndWatch</a></td>
<td><span class="no">No</span><span class="q">one taste profile for the server</span></td>
<td><span class="no">No</span></td>
<td><span class="yes">Yes</span><span class="q">Home, Recommended and Friends toggles per collection</span></td>
<td><span class="yes">Yes</span><span class="q">no AI</span></td>
<td><span class="yes">Yes</span><span class="q">v1.6.8, 11 Apr 2026</span></td>
<td class="compare__pick">your household can&rsquo;t choose, or you want a Kometa config builder</td>
</tr>
<tr>
<td><a href="#kometa">Kometa</a></td>
<td><span class="no">No</span><span class="q">library-wide collections</span></td>
<td><span class="no">No</span></td>
<td><span class="yes">Yes</span><span class="q">per collection, for everyone</span></td>
<td><span class="yes">Yes</span><span class="q">no AI</span></td>
<td><span class="yes">Yes</span><span class="q">v2.5.5, 11 Nov 2026</span></td>
<td class="compare__pick">you want to organise the library you already have</td>
</tr>
<tr>
<td><a href="#suggestarr">SuggestArr</a></td>
<td><span class="no">No</span><span class="q">it adds files, not rows</span></td>
<td><span class="no">No</span></td>
<td><span class="no">No</span></td>
<td><span class="yes">Yes</span><span class="q">AI is optional</span></td>
<td><span class="yes">Yes</span><span class="q">v3.9.0, 28 Dec 2026</span></td>
<td class="compare__pick">you want new content added automatically</td>
</tr>
<tr>
<td><a href="#playlisterr">playlisterr</a></td>
<td><span class="partial">Partial</span><span class="q">a playlist per person and library, not a row</span></td>
<td><span class="yes">Yes</span><span class="q">a playlist belongs to one account</span></td>
<td><span class="no">No</span><span class="q">its collection mode can, for everyone</span></td>
<td><span class="no">No</span><span class="q">needs a model: Ollama or an OpenAI-compatible service</span></td>
<td><span class="yes">Yes</span><span class="q">no releases; last commit 12 Oct 2026</span></td>
<td class="compare__pick">you want private picks without Plex Pass and can run a model</td>
</tr>
<tr>
<td><a href="#plexmind">PlexMind</a></td>
<td><span class="partial">Partial</span><span class="q">playlists; the owner gets Watchlist entries</span></td>
<td><span class="yes">Yes</span><span class="q">for playlists</span></td>
<td><span class="no">No</span></td>
<td><span class="no">No</span><span class="q">a local model or a cloud service</span></td>
<td><span class="yes">Yes</span><span class="q">v1.0.29, 28 Dec 2026</span></td>
<td class="compare__pick">you have an NVIDIA graphics card and also want subtitles made or translated</td>
</tr>
<tr>
<td><a href="#tv-show-recommendations-for-plex">TV-Show-Recommendations-for-Plex</a></td>
<td><span class="partial">Partial</span><span class="q">via labels</span></td>
<td><span class="no">No</span><span class="q">its README explains hiding by hand</span></td>
<td><span class="no">No</span><span class="q">labels only</span></td>
<td><span class="yes">Yes</span><span class="q">no AI</span></td>
<td><span class="no">No</span><span class="q">v2.2, 19 Mar 2025</span></td>
<td class="compare__pick">you want a small script you can run by hand or from cron</td>
</tr>
<tr>
<td><a href="#plex-recommendations-ai">plex-recommendations-ai</a></td>
<td><span class="no">No</span><span class="q">one shared collection</span></td>
<td><span class="no">No</span></td>
<td><span class="no">No</span></td>
<td><span class="no">No</span><span class="q">OpenAI required</span></td>
<td><span class="no">No</span><span class="q">no releases; last commit May 2023</span></td>
<td class="compare__pick">listed for completeness</td>
</tr>
</tbody>
</table>
</div>

<p class="compare__key">Yes, No and Partial mean the same in every column, and a Partial says why in the cell. Unknown means the project&rsquo;s README does not say.</p>

## Tool by tool

### Shortlist

Per-user rows (Picked for You, Because you watched, Watch it again, seasonal picks and more) built
from each person's own watch history and hidden from the other people you share with, using Plex share filters. The server
owner still sees every row in the library.
Plex-only, MIT, with AI optional. Install steps and requirements are in [Getting started](getting-started.md).

### Immaculaterr

[ohmzi/Immaculaterr](https://github.com/ohmzi/Immaculaterr). The most feature-dense of these.
Event-driven as well as scheduled: when someone finishes a film or an episode it can build
their rows straight away, alongside scheduled refreshes, discovery and library cleanup. Builds a lot
of named collections ("Based on your recently watched", "Change of Taste", "Fresh Out Of The Oven"),
supports profiles with their own users, media types and filters, and integrates with Radarr and
Sonarr. Ships on both GHCR and Docker Hub.

Gives each monitored person separate rows and separate history. Its FAQ says rows for the people you share with are
pinned to Friends' Home, which all of them see. It makes no claim to hide one person's rows from another. Licensed under its own
terms, not a standard open-source licence.

### Curatarr

[OrchestratedChaos/curatarr](https://github.com/OrchestratedChaos/curatarr). Analyses each user's
watch history and scores unwatched library content by keyword, genre, cast and director similarity,
creating per-user collections that update automatically. Also generates external watchlists so you
know what to acquire next, and groups picks by streaming availability.

By default it hides each user's collection from other users with Plex label restrictions. Its own FAQ
calls this UI-level separation and not access control: the server owner sees every collection,
and someone who knows a collection's ID can still fetch it through the Plex API. Shortlist uses the same Plex labels,
so read that warning for both. You pin the collections to the Home screen yourself.

Distributed as standalone binaries for Windows, macOS (Apple Silicon) and Linux, as a container image,
and from source. The binaries need no Docker, which makes it the easiest install here. Licensed
MIT up to version 2.17.0, AGPL-3.0 since.

### Diskovarr

[Lebbitheplow/diskovarr](https://github.com/Lebbitheplow/diskovarr). A different shape: a separate
discovery app your users sign into, for Plex and Jellyfin, rather than rows on the Home screen. Personalised
carousels with reason tags, watchlist sync, a request queue that routes to Overseerr, Radarr and
Sonarr, reviews and a yearly "Wrapped". Its feature surface is much broader than Shortlist's.

It does write Plex collections from its lists, with a promotion setting per collection, but it makes
no claim to hide them from other accounts, so they are not private per user. Node and SQLite. The
README says MIT; the repository has no licence file.

### Conjurr

[yungsnuzzy/conjurr](https://github.com/yungsnuzzy/conjurr). Reads Plex watch history through
Tautulli and asks Gemini, Mistral or a model on OpenRouter what each person should watch next. The results appear on its own web
page: an admin view with a user picker, and a user mode where someone enters their Plex email or
username. It checks your Plex library for which picks you already have.
[newsletterr](https://github.com/jma1ice/newsletterr) can pull its picks into the emails it
sends.

It writes nothing to Plex. No licence file in the repository.

### Nextt

[WhiskeyCoder/Nextt](https://github.com/WhiskeyCoder/Nextt). A self-hosted what-to-watch dashboard
for Plex or Jellyfin. It reads your 4 to 5 star ratings, or recent watch history if you don't
rate, fetches matching titles from TMDB, and sends requests to Overseerr or Jellyseerr. No AI. Ships
as a Docker image.

One profile per install: a single Plex token or Jellyfin user. MIT.

### SeekAndWatch

[softerfish/seekandwatch](https://github.com/softerfish/seekandwatch). A "what should we watch?"
dashboard first. Connects Plex, Tautulli, TMDB, Radarr and Sonarr in one place, with Smart Discovery
from your watch history, a Kometa config builder that saves you writing YAML, and Tautulli trending.
It also builds preset collections, each with its own Home, Recommended and Friends visibility.
There's a hosted Cloud beta so friends can request without access to your apps.

### Kometa

[kometa.wiki](https://kometa.wiki/). Formerly Plex Meta Manager. A metadata and collection builder: it
creates collections from rules you write in YAML (by genre, by decade, by IMDb or MDBList list and more) and
manages artwork and metadata. Its charts can show what is popular on your server through Tautulli or Tracearr.
It doesn't pick titles for a person. A smart collection it builds can leave out what the person looking at it has watched
(`collection_filtering: user`), and its playlists can be sent to chosen people, each getting the same list.

Shortlist runs alongside it without touching its collections
([FAQ](faq.md#will-it-fight-with-kometa)). A workable split is Kometa for the shared shelves (genres,
franchises, Top 250) and Shortlist for the rows that differ per person.

### playlisterr

[JamesClayPatton/playlisterr](https://github.com/JamesClayPatton/playlisterr). A model you connect picks unwatched titles
from your library for each person and gives a reason for each. The result is a playlist, which Plex keeps private to the
account it belongs to, so it needs no Plex Pass and no share filters. The trade is where it shows: under Playlists, and not as a
row on the Home screen. Managed users without a token are skipped. People with little history get a shared "House
Picks" list. AGPL-3.0.

### PlexMind

[FineChAInesium/PlexMind](https://github.com/FineChAInesium/PlexMind). Mainly a tool that makes and translates subtitles,
which also recommends. Each person gets a playlist, and the owner's picks go on their Watchlist. Its README asks for an
NVIDIA graphics card with 8 GB or more. MIT.

### SuggestArr

[giuseppe99barchetta/SuggestArr](https://github.com/giuseppe99barchetta/SuggestArr). Watches what
you recently played and requests similar content through Seerr, or straight to Radarr and Sonarr.
Works with Plex, Jellyfin and Emby. Its output is new files on your disk, not a row on anyone's home
screen.

### TV-Show-Recommendations-for-Plex

[netplexflix/TV-Show-Recommendations-for-Plex](https://github.com/netplexflix/TV-Show-Recommendations-for-Plex).
A well-documented Python script that you run yourself. Builds a taste profile from watch history,
scores unwatched shows, and can label them in Plex or push new titles to Sonarr via Trakt. Reads
other users' history through Tautulli. A companion
[Movie Recommendations](https://github.com/netplexflix/Movie-Recommendations-for-Plex) script covers
films. Last updated March 2025, and no licence file.

### plex-recommendations-ai

[rocstack/plex-recommendations-ai](https://github.com/rocstack/plex-recommendations-ai). Creates a
single collection of recommendations using OpenAI over your watch history. One of the earliest tools
in this space; not per-user, and unchanged since May 2023. No licence file.

## Three questions that narrow the list

1. Do you want new content, or help with what you have? SuggestArr adds files to your library. Kometa
organises the files you have. Neither picks different titles for different people.

2. Do you need rows to be private, or just personal? _Personal_ means the titles are chosen for
one person. _Private_ means other people don't see them. A private row on the Home screen needs Plex's label restrictions on
share filters, a recent server version and Plex Pass ([per-user collections](plex-per-user-collections.md)). A playlist is
private without any of that, but people have to open Playlists to find it.

3. Does it need to coexist with what you already run? Check that whatever you pick scopes its
writes to its own collections, and if you run Kometa, that the two won't overwrite each other.

## Related kinds of tool

- Requests from a Plex Watchlist: [Pulsarr, Seerr and others](plex-watchlist-requests.md)
- Choosing a film as a group: [What to Watch on Plex, KinoSwipe and others](plex-movie-night.md)

## Related

- [How to improve Plex recommendations](improve-plex-recommendations.md), before installing anything
- [AI recommendations for Plex](plex-ai-recommendations.md): which tools need an API key and why
- [Per-user collections](plex-per-user-collections.md): the privacy mechanism, and how to do it by hand
