---
title: "AI and cost"
description: Shortlist works with no AI at all. What AI adds when you turn it on, which search backend to pick, and how to control what it costs.
heading: AI and cost
---

## What AI does, and what it costs

AI is off by default and Shortlist works without it. The provider is set to "None" and the AI
web-search source is off. With no AI you still get private, per-person rows built from TMDB and
Trakt, ranked by score, with plain "Because you watched..." reasons.

AI is used in three places, each optional:

- The **AI web-search source** finds acclaimed "what to watch next" titles the TMDB lists miss.
- An [AI row](#an-ai-row) has AI write its list of titles, and can ask for a new theme every few days.
- An [AI image poster](rows/placement.md#row-posters) has your AI provider draw a row's artwork.

With the provider set to **None**, all three are off, except that AI web search still runs through Exa.

Gathering candidates, ranking them and writing the "why" under each pick all run in code, with no
per-token cost.

Building a row takes four steps:

1. Find candidates. Every source you enabled looks for titles. The TMDB sources (similar and
   discover) and Trakt are plain lookups, free, and need no key beyond the ones you already set up.
   Only the AI web-search source uses your AI provider.
2. Keep only what you own. Everything found is matched against your library and against what the
   person has watched. Titles they've seen are dropped. Titles you don't have never go in a row; with
   [requests](requests.md) on, they can be requested.
3. Balance and rank. Shortlist takes a fair share from each source, so one source can't crowd out
   the rest, and scores the titles.
4. Deliver and explain. The top titles fill the row, each with a one-line "why" built from the
   title behind it, like "Because you watched Dune: more sci-fi".

### The source that uses AI

**AI web search** searches the live web for acclaimed, current "what to watch next" titles, then
keeps the ones you own. It is the only AI spend in an ordinary row's nightly build.

Shortlist turns each person's recent watches into web searches ("what to watch if you liked X") and
hands the results to your model, which picks from them. Because Shortlist does the searching, any
provider works, including a local Ollama, llama.cpp or LM Studio server with no internet access.

To give the AI guidance such as "prefer award-winning dramas" or "no horror", set a server-wide
default in **Settings → Defaults → Title sources**, or write it per row in the row editor under
**What goes in**. Shortlist still checks every suggestion against your library and what each person
may see. See [AI instructions](rows/how-a-row-is-filled.md#ai-instructions) for the modes.

Choose the search backend in **Settings → Connections → AI web search**, where that backend's
credentials also live:

| Backend                             | Works with                         | Trade-off                                           |
| ----------------------------------- | ---------------------------------- | --------------------------------------------------- |
| Your provider's own web search      | Claude, GPT, Gemini only           | No extra signup, but unavailable on local models    |
| [Exa](https://exa.ai) key           | Every provider, local included     | One extra free-tier signup; billed per search       |
| [SearXNG](https://docs.searxng.org) | Every provider, local included     | Free and self-hosted; you run and maintain it |
| [Keenable](https://docs.keenable.ai) | Every provider, local included    | Hosted; works without a key; rate limited per IP |

Gemini does not search for this task. It answers from its training data, so its picks age with the
model. The log says `Gemini answered from its own knowledge rather than searching` when this happens. To
have it read current articles, use Exa, SearXNG or Keenable. Claude and GPT both search. GPT costs about
1 cent per person per night and Claude about 10 cents.

Exa, SearXNG and Keenable work with local models, which can't reach the internet themselves. Exa bills
per search, reported separately from AI tokens. SearXNG is free, and Keenable is free without a key.
Results are cached for 7 days and shared across everyone on the server, so a popular film is searched
once for the whole server. Shortlist searches with the backend you pick and no other.

With your provider's own search, **Settings → Connections → AI web search** has a **Test web search** button. It
runs one real search, which your provider bills, and tells you if your plan or model can't search.

If a source fails during a run, such as an AI provider that stops answering, the run page lists it under
**Sources that failed** with the number of people, and the bell shows one alert.

### Ollama: raise the context window

Ollama's default context window is 2,048-4,096 tokens, and its OpenAI-compatible API can't raise it
per request. A Shortlist AI web-search prompt and its reply can need about 10,000 tokens, so Ollama cuts off the
start of the prompt (the instructions) and the model answers in prose. The run trace then says "the
local model answered in prose", and the Settings Test button warns below 16,384 when it can read the window. Set
`OLLAMA_CONTEXT_LENGTH=16384` (or higher) on the Ollama server and restart it. In docker-compose:
`environment: ["OLLAMA_CONTEXT_LENGTH=16384"]`.

### Exa, SearXNG or Keenable?

All three work with every provider.

- **Exa** returns extracted page text, roughly 800 characters per result, so the model reads more
  about each title. It needs no infrastructure, and the free tier covers about 1,000 searches a
  month. It bills per search beyond that.
- **SearXNG** returns the search engines' snippets, a couple of hundred characters each. There is no
  account or key, and it costs nothing.
- **Keenable** returns snippets, like SearXNG, and needs an AI provider to read them. It is hosted and
  works without an account, limited to 1,000 searches an hour per IP address. A key added in
  **Settings → Connections → AI web search** moves the same search to the keyed endpoint for higher
  limits. Keenable logs the query and the IP address with or without a key, and only an Enterprise
  zero-data-retention agreement changes that (see
  [Keenable's data and privacy page](https://docs.keenable.ai/data-privacy)). Queries are built from
  titles in your watch history, so choose it only if you are comfortable sending those to a third
  party. Shortlist asks for moderated results, as it does with SearXNG's safe search.

Exa has a **Search depth** setting next to the API key. It defaults to *Deep lite*, at $0.012 a
search instead of $0.007 for the cheaper modes, which return fewer usable titles and sometimes none.
Results are shared across everyone on the server, so the extra cost covers the whole roster.

Pick SearXNG if you already self-host and want no third-party account. Pick Keenable if you want
nothing to sign up for or run. Pick Exa if you'd rather not run another service. Only the backend
you pick is used.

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

An **AI row** is a row you describe in your own words. AI writes its list once, and nightly builds use no AI.

To make one:

1. In **Add a row**, choose the AI filter, then the **Describe a row** template.
2. Under **What should this row be?**, write what you want, for example "slow-burn heist films". It is used
   once, to write the list, and is not shown on Plex. Pick movies, shows or both.
3. Click **Write the list**. The AI proposes a theme: a name, rules, TMDB tags and genres, and about 60
   named titles with a one-line reason each.
4. Read the result. Shortlist shows how many titles it found on TMDB, how many are in your library,
   and how many survive the row's limits. Click **Adjust the list** and say what to change. You see what
   was added and removed (titles, tags and genres) before you keep anything. Tags and genres you added
   by hand stay unless the AI says to drop them.
5. Click **Try it** and choose a person. It runs the row for them without writing anything to Plex.
   You can try a row that is switched off.
6. Save. An AI row goes live like any other row. To look it over first, switch it off before you save.

Nightly builds fill each person's row from the saved theme (its tags, genres and named titles). They
keep to titles in your library the person hasn't watched and rank them by that person's taste, so two
people get different rows from the same theme. A title the AI named that your server
lacks is left out and never requested, so an AI row has no request settings.

Genres only match films. A list that covers TV shows alone has no genres, and is filled by its tags and titles.

An AI row fills only the kinds of title its AI named. If the list is films only, the row stays out of
your TV libraries even when the row covers both. If **Adjust the list** or an Explore theme drops a
kind, the row's existing collection in those libraries is removed on its next run.

A list is topped up once. When someone has watched most of the titles the AI named, their row starts
filling with tag and genre matches. The nightly **Pick new row themes** job then asks the AI once for
about 40 more titles and adds them, keeping everything already there. It does this once per theme. A
paused row or a missing provider is skipped.

In the editor, **Advanced: how the AI is instructed** (closed until you open it) shows what the AI is
told and lets you edit the guidance. **Usage** shows the tokens the row has spent. **Pause AI for this
row** stops spend but keeps filling from the saved theme every night.

An AI row needs an AI provider (Settings → Connections). With none, the AI half of the editor is hidden and
you can still edit the tags, genres and limits by hand. AI rows are per-person rows only.

### Explore: a new theme every few days

By default an AI row keeps the one theme you built. Switch it to **Pick a new theme every few days**
(Row → **What goes in**, under the list) and each person's row gets a fresh theme on a schedule. AI
rows are never shared rows, so two people on the same row can be on different themes.

- **Days each theme lasts** is 7 unless you change it (1 to 90).
- **What kinds of lists should it pick?** is optional. Blank, the AI chooses from each person's
  watching. Write "cosy mysteries" and every theme leans that way.
- Each change costs one call to your AI provider per person, counted against the row's usage.
- The next theme is written a day before it starts. On each person's card, **Change it** lets you say
  what to change (you see what would be added and removed first) and **Pick another** asks for a
  different one. Both need AI not to be paused, and neither touches Plex. The row picks up the new
  theme the next time it builds.
- Someone who muted the row stays listed, marked **Muted**. No theme is written for them.
- The last six themes for each person are listed, and Shortlist won't pick those again soon.

The **Pick new row themes** job does the switching and writing. It runs once a day by default. Change
or switch off its schedule on the **Jobs** page. While the AI is paused for the row, the person keeps
their current theme, and this is not counted as an error. If the AI is unreachable or TMDB has no key,
they keep it too and the problem shows on **Activity → Errors**.

### How a row changes over time

These controls are on AI rows only.

- **How much changes each time.** How much of the row is swapped for new titles on each refresh: *A
  little (about a fifth)*, *A third (usual)*, *Half*, or *Almost everything*.
- **Don't repeat a title for N days.** Off by default. When on (1 to 365 days, 30 to start), a title
  that has been in the person's row stays out for that long, counted from the first time it was shown.
  It never removes a title the row is keeping tonight. It only stops it coming back as a new pick.
- **Keep out titles already in.** Tick other per-person rows to keep their titles out of this one for
  the same person. None by default. A row built earlier in the same run is kept out exactly. A row
  built later is kept out by what it showed on its previous run.

If a row stops changing, a long no-repeat period or several keep-out rows can leave too few
titles. When that would leave nothing new to pick, Shortlist ignores the controls for that night and
says so in the run, so titles can repeat. A small pool also makes the row shorter than its size.
Shorten the days, untick a row, or widen the theme's limits. A theme with only a few named titles
keeps rotating among them unless the no-repeat control is on.

### Tuning AI cost

Most of the nightly cost comes from the AI web-search source. Anthropic, OpenAI and Google charge per token. A
local Ollama or OpenAI-compatible server is free but runs on your own hardware. Levers, roughly
cheapest first:

1. **Turn AI web search off, or limit which rows use it.** A row can override the global sources
   (Rows → Edit). Keep AI web search on the rows that benefit and let the rest use the free TMDB and
   Trakt sources.
2. **Search fewer recent watches.** With Exa, SearXNG or Keenable, the source runs one web search per
   recent watch, so lowering how many it looks at (Settings → Defaults → Refresh & variety) cuts
   searches. With your AI provider's own search this number has no effect: use the other steps here.
3. **Use a small model.** A fast or mini model such as Claude Haiku, GPT-6 Luna or Gemini Flash is
   enough to read a few search results.
4. **Run less often.** A longer schedule means fewer searches.
5. **Use a local model.** An Ollama or LM Studio server on your own hardware costs nothing per run.
   It needs Exa, SearXNG or Keenable, since a local model can't search the web itself. See
   [the backend table above](#the-source-that-uses-ai).

To see where the tokens go, open a run (Runs → click a run) to see its **total AI tokens**, a
per-person breakdown by what the AI did, and any **web searches**, which are counted separately
because a search is billed or rate-limited per request. Hover the AI tokens figure to see input and
output apart, because output costs several times more.

The token figure is input plus output as your provider reported it, which is what it bills on. With
Claude every token sent and received counts. OpenAI and Gemini include input they served from their own prompt cache,
which they bill at a discount. The 7-day web-search cache saves searches, not tokens.
