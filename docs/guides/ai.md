---
title: "AI and cost"
description: Shortlist works with no AI at all. What AI adds when you turn it on, which search backend to pick, and how to control what it costs.
heading: AI and cost
---

## What AI does, and what it costs

AI is off by default: no AI is connected and the AI web-search source is off. You still get
private, per-person rows built from TMDB, Trakt and your own libraries, ranked by score, with "Because you watched..."
reasons.

AI is used in these places, each optional:

- The **AI web-search source** finds acclaimed "what to watch next" titles the TMDB lists miss.
- The [**AI names similar titles** source](title-sources.md#recommendation-sources) finds titles like the ones people watched.
- An [AI row](#an-ai-row) has AI write its list of titles, and can ask for a new theme every few days.
- An [AI row with a new list on a schedule](#ai-rows-with-a-new-list-on-a-schedule) has the AI look things up each time.
- A [movie night](rows.md#movie-night-together) with a mood has the AI choose among the films that qualify.
- The [picks email](requests.md#email-people-their-picks) has the AI pick the titles to request and word their reasons.
- Each email's [own template](requests.md#use-your-own-template) can be changed by asking the AI.
- A [**Titles to ask for** row](requests.md#show-them-in-plex) has the AI pick the titles and word the reasons. You can
  also have it [find the titles](requests.md#let-ai-find-the-titles).
- The weekly [suggestions](rows.md#suggestions) can propose one new row.
- [**Find ideas**](rows.md#ideas-from-your-ai) under **Rows → Suggest rows** suggests rows from what people here watch.
- An [AI image poster](rows/placement.md#row-posters) has your AI provider draw a row's artwork.
- [**Ask Shortlist**](#ask-shortlist) answers your questions about your server.
- [Library search](title-sources.md#search-with-your-ai) has the AI read what you type, once you let it.
- On the Library page, the AI picks titles you own [for one person](title-sources.md#pick-for-someone), or for anyone with
  [**Look further with AI**](title-sources.md#look-further).

With no AI connected, these are off, except AI web search through Exa.

Each row is built in four steps:

1. Every source you enabled looks for titles. TMDB (similar and discover), Trakt and
   [Similar titles in your library](title-sources.md#from-your-library) cost nothing.
2. Titles that are not in your library, or that the person has seen, are dropped. With
   [requests](requests.md) on, missing titles can be requested.
3. Each source gets a fair share, and the titles are scored.
4. The top titles fill the row, each with a one-line "why", like "Because you watched Dune: more
   sci-fi".

### Connect an AI

Shortlist uses one AI at a time, for every AI job. Setup and **Settings → Connections**, under **AI**, offer the
same choices:

- **API key** (recommended): Claude, OpenAI or Gemini, billed by use.
- [**OpenRouter**](#openrouter): sign in, one account for Claude, GPT, Gemini and Grok models, billed by use.
- [**AI plan**](#use-an-ai-plan): sign in with your ChatGPT, Claude or GitHub Copilot plan, no key.
- **Your own server**: Ollama, LM Studio, vLLM or another OpenAI-compatible server, by its address.

Setup also offers **No AI for now**.

A key or server address is tested first, and replaces the AI you had once it answers. If the test fails, you see why
and the old AI stays in use. **Save anyway** switches to the new one without a passing test, for example when your own
server is off right now. Switching removes the saved key and model choices. A plan you signed in to stays
signed in: choose **AI plan**, then **Use this plan**.

In Settings, use **Change**, **Test** and **Remove** on the **AI** card. **Remove** stops AI features.

### OpenRouter

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

OpenRouter charges by use.

1. Press **Continue with OpenRouter**, then **Open OpenRouter**.
2. Approve Shortlist and copy the code OpenRouter shows you.
3. Paste it into Shortlist. If you typed it in, press **Finish sign-in**.

Shortlist saves the key OpenRouter gives it. It starts on a cheap model, which you can change on the
**AI** card in Settings. If the key stops working, press **Change** on that card, then **Sign in again**. It
keeps the models you chose.

OpenRouter works like your own AI server: web search needs Exa, SearXNG or Keenable, and it can't draw AI
posters.

### The source that uses AI

**AI web search** searches the live web for acclaimed, current "what to watch next" titles and keeps
the ones you own.

With your provider's own search (the default), the model searches by itself. With Exa, SearXNG or
Keenable, Shortlist searches the web for titles like each person's recent watches and your model picks
from the results, so any AI works, including a plan or a local Ollama, llama.cpp or LM Studio server with
no internet access.

To give the AI guidance such as "prefer award-winning dramas" or "no horror", set a server-wide
default in **Settings → Defaults → Where picks come from**, or write it per row in the row editor under
**What goes in**. See [AI instructions](rows/how-a-row-is-filled.md#ai-instructions).

An [AI plan](#use-an-ai-plan), OpenRouter and your own server need Exa, SearXNG or Keenable.

[Connect your AI](#connect-an-ai) under **Settings → Connections**. Choose the search backend in
**Settings → Connections → AI web search**, where that backend's
credentials also live:

| Backend                             | Works with                         | Trade-off                                           |
| ----------------------------------- | ---------------------------------- | --------------------------------------------------- |
| Your provider's own web search      | Claude, GPT and Gemini API keys    | No extra signup. Gemini answers without searching   |
| [Exa](https://exa.ai) key           | Every provider, local included     | One extra free-tier signup; billed per search       |
| [SearXNG](https://docs.searxng.org) | Every provider, local included     | Free and self-hosted; you run and maintain it |
| [Keenable](https://docs.keenable.ai) | Every provider, local included    | Hosted; works without a key; rate limited per IP |

Gemini doesn't search for this task. It answers from what it already knows, so it can miss the newest
titles. The log then says `Gemini answered from its own knowledge rather than searching`. To have it
read current articles, use Exa, SearXNG or Keenable. Claude and GPT both search. GPT costs about
1 cent per person per night and Claude about 10 cents.

Exa bills per search, reported separately from AI tokens. SearXNG is free, and Keenable is free
without a key. Their results are cached for 7 days and shared across the server, so a popular film is
searched once. Shortlist uses the backend you pick and no other.

With your provider's own search, the same card has a **Test web search** button. It runs one real
search, which your provider bills, and tells you if your plan or model can't search. With Gemini, **Test** asks
for a few titles without searching.

If a source fails during a run, such as an AI provider that stops answering, the run page lists it under
**Sources that failed** with the number of people, and the bell shows one alert.

### Ask Shortlist

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

**Ask Shortlist** is a panel where you ask about your server, such as "Which row do people watch most?",
ask how to do something, such as "How do I set up single sign-on?", or ask for a change, such as "Set up a
Christmas row". The button is in the sidebar, or at the top of the screen on a phone. When something is wrong, you can
also ask from **Have an issue?**.

It needs a [connected AI](#connect-an-ai), and the panel says how to connect one.
The model must be able to use tools.

It looks things up on your server and in these docs, which come with Shortlist, and links the page it used. You
can ask:

- what one person watched lately, and which of it came from a row
- why a title is in someone's row
- whether anything is failing: it reads your alerts, recent errors, failed jobs and the last runs
- what you have in your libraries, such as "Which comedies are under 90 minutes?"

A change shows as a card that lists what will change. Nothing changes until you click **Do it**.
A new row is for everyone, in every library that suits it, and switched on, unless you ask for something else.

If something fails and neither your settings nor these docs explain it, Ask Shortlist writes a bug report. Read it and
change what you like. **See if it’s already reported** looks for the same problem on GitHub. Then press **Open on GitHub**. Names, addresses and keys are
taken out, but GitHub shows the report to everyone, so read it first. Nothing is posted until you submit it there.

If someone can see a row or data that isn't theirs, or you find another security problem, it shows you how to report
that privately.

Questions about people send their names and what they watched to your AI provider, or to your AI plan's company when
you use a plan. Questions about problems send recent alerts, errors, failed jobs and the last runs, which can name
people. The conversation stays in your browser tab and is not saved on the server.

Each question costs tokens and has a limit. If you reach it, ask something narrower.

### Use an AI plan

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

Sign in with ChatGPT, Claude or GitHub Copilot to use your plan in Shortlist, with no API key. The plan does every
AI job an API key does with text, including a list for each person. It differs in these ways:

- It makes one list at a time, so a night with many lists takes longer.
- Everything counts towards your plan's limits.
- It can't draw AI posters. Those need an OpenAI or Gemini key.
- It can't use a provider's own web search, so [AI web search](#the-source-that-uses-ai) needs Exa, SearXNG or
  Keenable.

Shortlist uses one plan at a time. Signing in to another replaces it.

Before you sign in:

- Anthropic hasn't approved using a Claude plan in other apps. An API key is the safer choice.
- ChatGPT's company can limit or suspend accounts it thinks are misused.

#### Sign in to your plan

Open **Settings → Connections** and choose **AI plan** on the **AI** card, or choose it under **Connect an AI** during
setup. If an AI is already connected in Settings, click **Change** on the card first. Pick your plan and click **Continue with** its name.
Then follow the steps for it.

For ChatGPT:

1. The first time, click **Open security settings** and turn on **Enable device code sign-in for Codex**, near the
   bottom of the page. On a work account, your workspace's admin turns it on.
2. Copy the code Shortlist shows.
3. Click **Open ChatGPT**, sign in, enter the code within 15 minutes and allow access. ChatGPT asks about Codex, the
   program Shortlist signs in with. There is nothing to bring back to Shortlist.

If that doesn't work for you, click **Sign in another way**. It downloads nothing. On a server that can't run Codex,
Shortlist shows these steps straight away:

1. Click **Open ChatGPT**, sign in and allow Shortlist. You land on a page that can't load, which is expected.
2. Copy that page's whole address, which starts with `http://127.0.0.1`, and paste it into Shortlist within 10
   minutes. If you typed the address or dropped it in, click **Finish sign-in**.

For Claude:

1. Click **Open Claude**, sign in and allow access.
2. Copy the whole code the page shows and paste it into Shortlist. If you typed it in, click **Finish sign-in**.

For GitHub Copilot:

1. Copy the code Shortlist shows.
2. Click **Open GitHub**, sign in, enter the code and allow access. There is nothing to bring back to Shortlist.

Then choose a model and click **Test**.

#### The program Shortlist downloads

Shortlist downloads the company's own program at the first sign-in. Only ChatGPT's other way to sign in needs none:

| Plan           | Program     | Download |
| -------------- | ----------- | -------- |
| ChatGPT        | Codex       | 160 MB   |
| Claude         | Claude Code | 330 MB   |
| GitHub Copilot | Copilot CLI | 190 MB   |

It checks the download against the checksum the company gives and keeps it under `plans/` in the config folder. The
program keeps your sign-in, and Shortlist never reads it.

On Linux 5.13 or later with Landlock switched on, the program can open its own folder and the system's files, and
nothing of Shortlist's. On other systems it can open any file Shortlist can.

You need:

- about 1 GB free in the config folder
- 64-bit Intel, AMD or ARM Linux with glibc, so not Alpine (the Docker image works)
- a config folder that allows programs to run, so not one mounted `noexec`

#### Limits and sign-outs

If the plan reaches its limit, fails three times in a row or takes over an hour in one run, the rest of that run is
done without AI. The run page lists it under **Sources that failed** with the reason. If the company signs you out, AI features stop and the bell shows an alert. Click
**Sign in again** on the **AI** card, or change to another AI. Shortlist never moves to another AI by itself.

The plan's company gets what any [AI provider would](../faq.md#what-information-is-sent-to-the-ai).

**Sign out** disconnects the plan from Shortlist and deletes the program it downloaded, with its sign-in. If
Shortlist says the company may still list it, which is always the case for GitHub Copilot, remove it in your account
settings there. Look for the program's name, or for Shortlist if
you signed in to ChatGPT the other way.

**Manage usage**, shown for ChatGPT, Claude and GitHub Copilot, opens your usage on the company's site.

### Ollama: raise the context window

Ollama's default context window is 2,048-4,096 tokens, and Shortlist can't raise it per request. An
AI web-search prompt and its reply can need about 10,000 tokens, so Ollama cuts off the instructions
and the model answers in prose. The run trace then says "the local model answered in prose", and the
Settings **Test** button warns below 16,384 when it can read the window. Set
`OLLAMA_CONTEXT_LENGTH=16384` (or higher) on the Ollama server and restart it. In docker-compose:
`environment: ["OLLAMA_CONTEXT_LENGTH=16384"]`.

### Exa, SearXNG or Keenable?

- **Exa** returns page text, about 800 characters per result, so the model reads more about each
  title. It also works with no AI connected. The free tier covers about 1,000 searches a
  month, and it bills per search beyond that.
- **SearXNG** returns short snippets and needs an AI provider to read them. There is no account or key,
  and it costs nothing.
- **Keenable** also returns snippets and needs an AI provider. It is hosted and works without an
  account, limited to 1,000 searches an hour per IP address. A key added in
  **Settings → Connections → AI web search** raises the limit. Keenable logs the query and the IP
  address with or without a key, and only an Enterprise zero-data-retention agreement changes that (see
  [Keenable's data and privacy page](https://docs.keenable.ai/data-privacy)). Queries are built from
  titles in your watch history, so choose it only if you are comfortable sending those to a third
  party. Shortlist asks for moderated results, as it does with SearXNG's safe search.

Exa has a **Search depth** setting next to the API key. It defaults to *Deep lite*, at $0.012 a
search. The cheaper modes cost $0.007 and return fewer usable titles, sometimes none.

To set SearXNG up: Shortlist uses SearXNG's JSON API, which is off in a stock install. Add `json`
to `search.formats` in SearXNG's `settings.yml` and restart it:

```yaml
search:
  formats:
    - html
    - json
```

Without it SearXNG answers `403`, and the **Test** button reports this. If your instance has its bot
`limiter` on, allow Shortlist's address through, or it may be rate-limited.

SearXNG forwards each query to public search engines, so your queries leave your network. If every
engine fails, **Test** lists which ones, and you can enable different ones in SearXNG's own settings.

### An AI row

An **AI row** is a row you describe in your own words. This section is about one that keeps the same list:
AI writes it once, and nightly builds use no AI. For a row that changes by itself, see
[a new list on a schedule](#ai-rows-with-a-new-list-on-a-schedule).

To make one:

1. Click **Add a row** and pick **AI row**.
2. Under **What should this row be?**, write what you want, for example "slow-burn heist films", or
   start from an example.
   The request is not shown on Plex. For films only or shows only, say so here. Leave **Keep the same list** chosen.
3. Choose the [name](#naming-an-ai-row) and who gets the row, then click **Write the list**. The AI proposes a
   theme: a name, rules, TMDB tags and genres, and about 60 named titles with a one-line reason each.
4. Check how many titles were found on TMDB and how many are on your server. To change the list, say
   what to change under **Adjust the list**. You see what would be added and removed before anything is
   kept. Tags and genres you added by hand stay unless the AI says to drop them.
5. Click **Add row**. To look it over before it goes live, switch it off on the **Rows** page.
6. Open the row, go to **Try it**, choose a person and click **Try it**. Nothing is written to Plex,
   and it works on a row that is switched off.

The AI names the row in the [language you chose for row names](rows.md#row-names-in-your-language).

Nightly builds fill each person's row from the saved theme. They keep to titles in your library the
person hasn't watched and rank them by that person's taste, so two people get different rows from the
same theme. A title the AI named that your server lacks is never requested, so an AI row has no request
settings.

Genres only match films, so a TV-only list is filled by its tags and titles. When the AI names genres, a row uses
the films that match both a tag and a genre. With fewer than 100 of those, films with a tag or two genres are
added, and then films with one genre. Titles the AI named are always kept.

An AI row fills only the kinds of title its AI named. If the list is films only, the row stays out of
your TV libraries even when the row covers both. If **Adjust the list** or an Explore theme drops a
kind, the row's collection in those libraries is removed on its next run.

A list is topped up once. When someone has watched most of the titles the AI named, their row starts
filling with tag and genre matches. The nightly **Pick new row themes** job then asks the AI for about
40 more titles. A paused row or a missing provider is skipped.

In the editor, **Advanced: how the AI is instructed** shows what the AI is told and lets you edit the
guidance. Below it are the tokens the row has used. **Pause AI for this row** stops the spend, and the
row keeps filling from its saved theme.

Writing the list needs a [connected AI](#connect-an-ai). Without one, you can still edit its tags,
genres and limits by hand. AI rows are per-person rows only.

### Naming an AI row

- **Let the AI name it** gives the row the name the AI picks with its list. A row that makes new lists gets a new
  name with each one. If your request names a subject, the AI is told to keep the name. An
  [Explore](#explore-a-new-theme-every-few-days) row gets a new name with each theme.
- **Use my own name** keeps the name you type, whatever list the AI makes.

To change it on a saved row, press **Rename on Plex**.

### Explore: a new theme every few days

By default an AI row keeps the one theme you built. To give each person a fresh theme on a schedule,
choose **Pick a new theme every few days** under the list in **What goes in**. Two people on the same
row can be on different themes.

- **Days each theme lasts** is 7 unless you change it (1 to 90).
- **What kinds of lists should it pick?** is optional. Blank, the AI chooses from each person's
  watching. Write "cosy mysteries" and every theme leans that way.
- Each change asks your AI once per person.
- **Hide the row when it has too few titles** takes the row down in a library where fewer titles than
  your number fit that person. Setting a row to Explore turns it on at 5, or at the number the row had
  before. It stays off on a row that is already on Explore. The row comes back on the first run where enough
  titles fit. If the row's size is below your number, a full row is enough.
- The next theme is written a day before it starts. On each person's card, **Change it** edits it and
  **Pick another** asks for a different one. Both need AI not to be paused. The row uses the new theme
  the next time it builds.
- Someone who muted the row is marked **Muted**, and no theme is written for them.
- The last six themes for each person are listed, and Shortlist won't pick those again soon.

The **Pick new row themes** job does the switching and writing. It runs once a day. Change or switch off
its schedule on **Activity → Jobs**. While the AI is paused for the row, people keep their current
theme. If the AI is unreachable or TMDB has no key, they keep it too and the problem shows on
**Activity → Errors**.

### AI rows with a new list on a schedule

In the [`:dev` image](../getting-started.md#release-channels) until the next release.

This kind of AI row is for a request that changes with time, such as "what people are talking about this
week". Each time it is due, the AI looks things up in steps and makes a new list from titles your
libraries already hold. It needs a [connected AI](#connect-an-ai) and a model that can use tools.

To make one:

1. Click **Add a row**, pick **AI row**, write what you want, choose **New list every** and a number of days
   (an example under the box can fill in both, with the settings that suit it), choose the [name](#naming-an-ai-row) and who gets the row, then click **Continue**.
2. Under **What should this row do?**, check your request (10 to 2000 characters), or press **Examples** and pick one,
   **Simple** or **Detailed**. An example fills in the request and the settings that go with it, and you can
   change any of them.
3. Click **Try it** to see the list, each title's reason and what the AI looked up. Click a count such as
   **31 titles** to see what a look-up found. Nothing is saved or written to Plex, but it costs tokens.
4. Click **Add row**. Then open the row and click **Make a new list now**, which makes the list and builds
   the row. **Run now** on a row with no list makes one first, too.

<figure class="shot">
  <img src="{{ '/images/agent-row.webp' | relative_url }}" width="1440" height="1180" loading="lazy"
       alt="The AI row editor: the request in words, who it is for, what it can look at, and a tried list of eight films with what it looked up.">
  <figcaption><strong>Add a row → AI row</strong> after <strong>Try it</strong>.</figcaption>
</figure>

The settings:

- **Who it is for** is one list for everyone, or a list for each person. For everyone, it is one shared
  row and nobody's watch history is read. For each person, each list costs tokens. Changing this on a saved row
  drops its list.
- **New list every** is 1 to 90 days.
- **What it can look at** is [what the AI may use](#what-the-ai-can-look-at) to choose titles. Press it to
  open it. It opens by itself when something you switched on can't run.
- **Also ask for titles you don't have** lets it name up to 10 titles a list that your libraries lack. They wait on
  the [Requests page](requests.md). **Find missing titles** has to be on.
- **AI use**: **Stop after** (4 to 30 replies) and **Use at most** (20,000 to 500,000 tokens) limit what one list costs. One
  reply can hold several look-ups. Once a row has a list, the page shows what it used and what that comes to in
  a month.
- **What the AI is told** shows the instructions sent before your request.

**Rules for every list** holds the libraries, how many titles, the longest running time, release years, lowest
rating and, on a list for each person, already-watched titles. The AI works inside these, and Shortlist refuses
titles outside them. **Recent releases** is only a preference: your request wins if it says otherwise.
**Order on Plex** sets who sorts the row and the order. **The AI’s order** keeps the order the AI chose.

Under **Change something**, say what to do differently. It applies from the next list, and the last 10
changes are kept. If a list fails, the reason shows there and on **Activity → Errors**. The run pages'
**How we picked** shows what the AI looked up.

On a list for each person, their blocked titles and excluded genres are left out before the AI chooses. So are titles they have
watched, unless the row's **Already-watched titles** setting allows some.

The AI is told the row's years, running time, **Lowest rating** and **Recent releases** settings before it starts. It
is only offered library titles inside the first three; a title with no known year, length or rating is kept. Titles it
asks for are only checked against the years. **Recent releases** is a
preference, and your request wins over it. A change to any of these applies from the next list.

A list that fails or hits a limit leaves the row with its last one. After 3 automatic runs in a row that
spent tokens and made nothing, the next one waits the full number of days. **Make a new list now** still
works at once, unless the row's AI is paused. A scheduled run doesn't build a row with no list yet. Shortlist must
have read your libraries first: press **Check now** on the **Library** page, or wait for a nightly run.

To give these rows and Ask Shortlist their own model, set **Model for AI rows** on the **AI** card under
**Settings → Connections**. An AI plan has one model for everything.

#### What the AI can look at

- **Your library**, always: titles, plots, genres, cast, year, length, rating and when each was added. Only titles
  on your server can go in the row. It can also search by Rotten Tomatoes scores, so "films critics hated and
  audiences loved" works. [Where the scores come from](title-sources.md#search-your-library).
- **What they watched**, on a list for each person: their newest 20 to 200 titles, when they watched each, how much
  of it, and their rating. These go to your AI provider without the person's name. Its library searches put titles
  close to what they watched lately first, unless you ask for another order or
  [Compare titles by what they are about](title-sources.md#from-your-library) is off. Shows they stopped early don't
  count towards this, and neither do titles they rated low while **Respect Plex ratings** is on.
- **Their Watchlist**, on a list for each person: titles on it that your libraries have.
- **Similar titles**: titles in your library that are like one it names.
- **Search by description**: its library search also takes a plain description of a story, unless
  [Compare titles by what they are about](title-sources.md#from-your-library) is off.
- **What people here watch**: titles two or more people watched in the last 30 days. For a list that is the same for
  everyone, also how many people have ever watched a title, when two or more have. Nobody is named.
- **Trending charts**: what is popular on TMDB today and this week.
- **Web search**: at most 6 searches a list, or as many as you set (up to 20), through the search provider under **Settings → Connections → AI web search** (Exa,
  SearXNG or Keenable). On a list for each person, a search can name titles that person watched, never the person.

### How a row changes over time

These controls are on AI rows. Ordinary rows for each person have the last one too, and
[fill up differently](rows/how-a-row-is-filled.md#keeping-out-another-rows-titles).

- **How much changes each time** sets the share of titles swapped on each refresh: *A little (about a
  fifth)*, *A third (usual)*, *Half*, or *Almost everything*.
- **Don't repeat a title for a while** is off by default. When on (1 to 365 days, 30 to start), a title
  stays out until that many days after it was first shown in the person's row. Titles the row is
  keeping tonight stay.
- **Keep out titles already in** keeps the ticked rows' titles out of this one for the same person. A
  row built earlier in the same run is kept out exactly. A row built later is kept out by what it showed
  on its previous run.

A long no-repeat period or several keep-out rows can leave too few titles, and the row gets shorter or
stops changing. When there would be nothing new to pick, or fewer titles than the row's minimum,
Shortlist lets titles repeat that night. The run's **People** tab then says so on that row. Shorten the days, untick a
row, or widen the theme's limits.

### Tuning AI cost

Most of the nightly cost comes from AI web search. Anthropic, OpenAI and Google charge per token. A
local Ollama or OpenAI-compatible server is free but runs on your own hardware. Ways to spend less,
roughly cheapest first:

1. Turn AI web search off, or limit which rows use it (Rows → Edit).
2. With Exa, SearXNG or Keenable, search fewer watches. Each one is a search. Lower **Recent watches for
   AI web search** under **Settings → Defaults → Refresh & variety → More recommendation controls**.
   This has no effect with your AI provider's own search.
3. Use a small model such as Claude Haiku, GPT-6 Luna or Gemini Flash.
4. Run less often.
5. Use a local model. It costs no AI tokens, and needs Exa, SearXNG or Keenable to search.

To see where the tokens go, open a run from the **Runs** page. It shows **AI tokens** (hover to see
input and output, which costs several times more) and **Web searches**, counted separately.

The token figure is input plus output as your provider reported it, which is what it bills on. OpenAI
and Gemini include input they served from their own prompt cache, which they bill at a discount.
