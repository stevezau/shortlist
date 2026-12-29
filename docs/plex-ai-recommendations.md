---
title: AI recommendations for Plex
description: Where a language model helps with Plex recommendations, where it invents films you don't own, and how to run it locally with no API key.
heading: "AI recommendations for Plex: what works and what doesn't"
updated: 2026-12-26
byline: true
---

A language model ranks and explains a list of candidates well. It is bad at producing the list: it
suggests films you don't own, under alternate titles, and sometimes films that don't exist.

## The failure everyone hits first

The obvious design is to dump the watch history into a prompt, ask for ten recommendations and create
a collection from the answer.

- The model doesn't know what you own. It recommends from everything ever made, so on a 2,000-film
  library a row of ten becomes a row of three.
- Titles don't match cleanly. Films have alternate release titles, regional titles, remakes with the
  same name and years that disagree between sources.
- It invents titles occasionally, which an unattended nightly job will publish.
- It doesn't know what the person watched unless you put the history in the prompt, which costs
  tokens and gets truncated for people who watch a lot.

## The shape that works

Candidates come from your library, and the model ranks them.

1. Take what the person watched and finished.
2. Find similar titles through a metadata source ([TMDB](https://www.themoviedb.org/) similarity,
   shared genres, keywords, cast, crew) or a service like Trakt.
3. Filter to what is in your library and drop anything they have seen.
4. Hand that shortlist to the model and ask it to pick the best ten and say why.

The model chooses from a list you control, so every pick exists. Its job is a sentence explaining why
this film follows from that one.

Steps 1 to 3 need no AI.

## Do you need an API key?

Not for Shortlist. It does step 4 in code too, so without a model you still get personalised rows with a
reason on every pick. A model adds web search for recent titles that TMDB misses, and AI rows you
describe in your own words.

## Running a model locally

Ranking twenty candidates and writing ten short sentences is a small job. A modest local model on the
same machine as your server is enough. The usual options are [Ollama](https://ollama.com/),
llama.cpp, LM Studio, vLLM and LocalAI. They all answer requests the way OpenAI's service does, so a
tool built for OpenAI can usually be pointed at one by changing the web address. For Shortlist's web
search, a local model also needs [Exa, SearXNG or Keenable](guides/ai.md#the-source-that-uses-ai).

OpenRouter has its own sign-in: see [OpenRouter](guides/ai.md#openrouter). For another hosted gateway, such
as ollama.com's cloud, give **Your own AI server** the gateway's address and its key. A server on your own
network needs the address alone.

## What it costs on a cloud provider

Cost depends on how many people you have, how many runs per night and how much goes in each prompt.
Sending raw history instead of a summary, and rebuilding rows that haven't changed, make it larger.
[AI and cost](guides/ai.md) has figures and the settings that keep the bill down.

{% include seo-closing.html shot="run-detail.webp" shot_w="1440" shot_h="1400"
   shot_alt="A finished run in Shortlist: the result, duration, people and privacy summary, then the picks built for sarah, each with the reason it was chosen, such as Because you watched GoodFellas."
   shot_caption="A nightly run: every row says which watch it follows, so a bad pick can be traced to the watch behind it." %}

## Related

- [How to improve Plex recommendations](improve-plex-recommendations.md): the non-AI settings first
- [Plex watch history](plex-recommendations-watch-history.md#recommendations-from-each-persons-history): where candidates come from
- [Plex recommendation tools compared](plex-recommendation-tools.md): which tools require a key
- [AI and cost](guides/ai.md): provider setup and keeping the bill down in Shortlist
