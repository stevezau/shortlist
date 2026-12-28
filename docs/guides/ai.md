---
title: "AI and cost"
description: Shortlist works with no AI at all. What AI adds when you turn it on, which search backend to pick, and how to control what it costs.
heading: AI and cost
---

## What AI does, and what it costs

AI is off by default: the provider is **None** and the AI web-search source is off. You still get
private, per-person rows built from TMDB, Trakt and your own libraries, ranked by score, with "Because you watched..."
reasons.

AI is used in these places, each optional:

- The **AI web-search source** finds acclaimed "what to watch next" titles the TMDB lists miss.
- The [**AI matches** source](title-sources.md#recommendation-sources) has AI name titles like the ones people watched.
- An [AI row](#an-ai-row) has AI write its list of titles, and can ask for a new theme every few days.
- An [AI agent row](#ai-agent-rows) has the AI look things up and make a new list from what you ask for.
- A [movie night](rows.md#movie-night-together) with a mood has the AI choose among the films that qualify.
- The [missing titles email](requests.md#email-people-whats-missing) has the AI pick the titles and word the reasons.
- A [**Titles to ask for** row](requests.md#show-them-in-plex) has the AI pick the titles and word the reasons.
- The weekly [suggestions](rows.md#suggestions) can propose one new row.
- An [AI image poster](rows/placement.md#row-posters) has your AI provider draw a row's artwork.

With the provider set to **None**, all of these are off, except that AI web search still runs through Exa.

Each row is built in four steps:

1. Every source you enabled looks for titles. TMDB (similar and discover), Trakt and
   [From your library](title-sources.md#from-your-library) cost nothing.
2. Titles that are not in your library, or that the person has seen, are dropped. With
   [requests](requests.md) on, missing titles can be requested.
3. Each source gets a fair share, and the titles are scored.
4. The top titles fill the row, each with a one-line "why", like "Because you watched Dune: more
   sci-fi".

### The source that uses AI

**AI web search** searches the live web for acclaimed, current "what to watch next" titles and keeps
the ones you own.

With your provider's own search (the default), the model searches by itself. With Exa, SearXNG or
Keenable, Shortlist searches the web for titles like each person's recent watches and your model picks
from the results, so any provider works, including a local Ollama, llama.cpp or LM Studio server with
no internet access.

To give the AI guidance such as "prefer award-winning dramas" or "no horror", set a server-wide
default in **Settings → Defaults → Title sources**, or write it per row in the row editor under
**What goes in**. See [AI instructions](rows/how-a-row-is-filled.md#ai-instructions).

Add your AI provider under **Settings → Connections → AI provider**. Choose the search backend in
**Settings → Connections → AI web search**, where that backend's
credentials also live:

| Backend                             | Works with                         | Trade-off                                           |
| ----------------------------------- | ---------------------------------- | --------------------------------------------------- |
| Your provider's own web search      | Claude, GPT, Gemini only           | No extra signup, but unavailable on local models    |
| [Exa](https://exa.ai) key           | Every provider, local included     | One extra free-tier signup; billed per search       |
| [SearXNG](https://docs.searxng.org) | Every provider, local included     | Free and self-hosted; you run and maintain it |
| [Keenable](https://docs.keenable.ai) | Every provider, local included    | Hosted; works without a key; rate limited per IP |

Gemini does not search for this task. It answers from its training data, so its picks age with the
model. The log then says `Gemini answered from its own knowledge rather than searching`. To have it
read current articles, use Exa, SearXNG or Keenable. Claude and GPT both search. GPT costs about
1 cent per person per night and Claude about 10 cents.

Exa bills per search, reported separately from AI tokens. SearXNG is free, and Keenable is free
without a key. Their results are cached for 7 days and shared across the server, so a popular film is
searched once. Shortlist uses the backend you pick and no other.

With your provider's own search, the same card has a **Test web search** button. It runs one real
search, which your provider bills, and tells you if your plan or model can't search.

If a source fails during a run, such as an AI provider that stops answering, the run page lists it under
**Sources that failed** with the number of people, and the bell shows one alert.

### Ollama: raise the context window

Ollama's default context window is 2,048-4,096 tokens, and Shortlist can't raise it per request. An
AI web-search prompt and its reply can need about 10,000 tokens, so Ollama cuts off the instructions
and the model answers in prose. The run trace then says "the local model answered in prose", and the
Settings **Test** button warns below 16,384 when it can read the window. Set
`OLLAMA_CONTEXT_LENGTH=16384` (or higher) on the Ollama server and restart it. In docker-compose:
`environment: ["OLLAMA_CONTEXT_LENGTH=16384"]`.

### Exa, SearXNG or Keenable?

- **Exa** returns page text, about 800 characters per result, so the model reads more about each
  title. It also works with the provider set to **None**. The free tier covers about 1,000 searches a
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

An **AI row** is a row you describe in your own words. AI writes its list once, and nightly builds use
no AI.

To make one:

1. Click **Add a row**, pick **AI row**, then click **Continue**.
2. Under **What should this row be?**, write what you want, for example "slow-burn heist films". It is
   not shown on Plex. Pick movies, shows or both.
3. Click **Write the list**. The AI proposes a theme: a name, rules, TMDB tags and genres, and about 60
   named titles with a one-line reason each.
4. Check how many titles were found on TMDB and how many are on your server. To change the list, say
   what to change under **Adjust the list**. You see what would be added and removed before anything is
   kept. Tags and genres you added by hand stay unless the AI says to drop them.
5. Click **Add row**. To look it over before it goes live, switch it off on the **Rows** page.
6. Open the row, go to **Try it**, choose a person and click **Try it**. Nothing is written to Plex,
   and it works on a row that is switched off.

To have the AI write theme names in another language, set **Settings → Defaults → Language for row names**.

Nightly builds fill each person's row from the saved theme. They keep to titles in your library the
person hasn't watched and rank them by that person's taste, so two people get different rows from the
same theme. A title the AI named that your server lacks is never requested, so an AI row has no request
settings.

Genres only match films, so a TV-only list is filled by its tags and titles.

An AI row fills only the kinds of title its AI named. If the list is films only, the row stays out of
your TV libraries even when the row covers both. If **Adjust the list** or an Explore theme drops a
kind, the row's collection in those libraries is removed on its next run.

A list is topped up once. When someone has watched most of the titles the AI named, their row starts
filling with tag and genre matches. The nightly **Pick new row themes** job then asks the AI for about
40 more titles. A paused row or a missing provider is skipped.

In the editor, **Advanced: how the AI is instructed** shows what the AI is told and lets you edit the
guidance. Below it are the tokens the row has used. **Pause AI for this row** stops the spend, and the
row keeps filling from its saved theme.

An AI row needs an AI provider (**Settings → Connections → AI provider**). With none, you can still edit its tags,
genres and limits by hand. AI rows are per-person rows only.

### Explore: a new theme every few days

By default an AI row keeps the one theme you built. To give each person a fresh theme on a schedule,
choose **Pick a new theme every few days** under the list in **What goes in**. Two people on the same
row can be on different themes.

- **Days each theme lasts** is 7 unless you change it (1 to 90).
- **What kinds of lists should it pick?** is optional. Blank, the AI chooses from each person's
  watching. Write "cosy mysteries" and every theme leans that way.
- Each change costs one call to your AI provider per person.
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

### AI agent rows

To try one without making a row, open **Library → Try an AI row**.

An **AI agent** row is for a request that changes with time, such as "what people are talking about this
week". Each time it is due, the AI looks things up in steps and makes a new list from titles your
libraries already hold. It needs an AI provider and a model that can use tools.

To make one:

1. Click **Add a row**, pick **AI agent**, name it, choose who gets it, then click **Continue**.
2. Under **What should this row do?**, write 10 to 2000 characters, or pick one of the **Starting ideas**. An idea
   fills in the request and the settings below it, and you can change any of them.
3. Click **Try it** to see the list, each title's reason and what the AI looked up. Nothing is saved or
   written to Plex, but it costs tokens.
4. Click **Add row**. Then open the row and click **Make a new list now**, which makes the list and builds
   the row. **Run now** on a row with no list makes one first, too.

<figure class="shot">
  <img src="{{ '/images/agent-row.webp' | relative_url }}" width="1440" height="1180" loading="lazy"
       alt="The AI agent page: the request in words, who it is for, what it can look at, and a tried list of eight films with what it looked up.">
  <figcaption><strong>Add a row → AI agent</strong> after <strong>Try it</strong>.</figcaption>
</figure>

The settings:

- **Who it is for** is one list for everyone, or a list for each person. For everyone, it is one shared
  row and nobody's watch history is read. For each person, each list costs tokens. Changing this on a saved row
  drops its list.
- **New list** is every day, every 3 days or every week.
- **What it can look at** is [what the AI may use](#what-an-ai-agent-can-look-at) to choose titles.
- **Also ask for titles you don't have** lets it name up to 10 titles a list that your libraries lack. They wait on
  the [Requests page](requests.md). **Find missing titles** has to be on.
- **Stop after** (4 to 30 replies) and **Use at most** (20,000 to 500,000 tokens) limit what one list costs. One
  reply can hold several look-ups. Once a row has a list, the page shows what it used and what that comes to in
  a month.
- **What the AI is told** shows the instructions sent before your request.

Under **Change something**, say what to do differently. It applies from the next list, and the last 10
changes are kept. If a list fails, the reason shows there and on **Activity → Errors**. The run pages'
**How we picked** shows what the AI looked up.

On a list for each person, their blocked titles and excluded genres are left out before the AI chooses. So are titles they have
watched, unless the row's **Already-watched titles** setting allows some.

The agent is only offered titles inside the row's year and running-time limits. A minimum rating applies
only to a row with a list for each person.

A list that fails or hits a limit leaves the row with its last one. After 3 automatic runs in a row that
spent tokens and made nothing, the next one waits the full number of days. **Make a new list now** still
works at once. A scheduled run doesn't build a row with no list yet. Shortlist must
have read your libraries first: press **Check now** on the **Library** page, or wait for a nightly run.

To give these rows their own model, set **Model for AI agent rows** under **Settings → Connections → AI provider**.

#### What an AI agent can look at

- **Your library**, always: titles, plots, genres, cast, year, length, rating and when each was added. Only titles
  on your server can go in the row.
- **What they watched**, on a list for each person: their newest 20 to 200 titles, when they watched each, how much
  of it, and their rating. These go to your AI provider without the person's name.
- **Their Watchlist**, on a list for each person: titles on it that your libraries have.
- **Similar titles**: titles in your library that are like one it names.
- **Search by description**: its library search also takes a plain description of a story, unless
  [Compare titles by what they are about](title-sources.md#from-your-library) is off.
- **What people here watch**: titles two or more people watched in the last 30 days. Nobody is named.
- **Trending charts**: what is popular on TMDB today and this week.
- **Web search**: at most 6 searches a list, or as many as you set (up to 20), through the search provider under **Settings → Connections → AI web search** (Exa,
  SearXNG or Keenable). On a list for each person, a search can name titles that person watched, never the person.

### How a row changes over time

These controls are on AI rows only.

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
