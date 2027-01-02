---
title: "Reference: settings"
description: Every Shortlist settings key with its default, grouped by area, per-row request overrides, and what changes on Plex the moment you save one.
heading: Settings reference
updated: 2026-12-26
---

## Finding and saving settings

Settings has four tabs, each with its own address:

- **Connections** (`/settings/connections`): Plex, TMDB, AI (API key, OpenRouter, AI plan, your own server), [AI assistants](../guides/assistant-access.md), AI web search, Tautulli, Trakt, MDBList,
  Overseerr or Jellyseerr, Radarr, Sonarr, and the webhook with its alert events.
- **Defaults** (`/settings/defaults`): Where picks come from, Refresh and variety, Row defaults and Row placement.
- **Requests** (`/settings/requests`), with a menu of its own: How it works, Basics (find missing titles, where
  requests go, approval and [Watchlist requests](../guides/requests.md#titles-from-plex-watchlists)), Which titles,
  Download options, [Email](../guides/requests.md#email-people-their-picks) and
  [Titles to ask for](../guides/requests.md#show-them-in-plex).
- **System** (`/settings/system`): retention, console log detail, people at once, the Plex request
  timeout, **Pause all people**, the **Plex audit**, [Single sign-on](../guides/single-sign-on.md), API access
  and the Danger zone (connect a replacement Plex server, and the full uninstall).

The search box finds a setting by name and jumps to it. **Disabled people see no rows at all** is on the Privacy
page, and the search box points you there. Links such as `/settings#defaults` or
`/settings#api-access` open the tab that holds that section.

Changes save automatically, except connection forms, which have save and test buttons. Number fields apply their
bounds when you leave the field or press Enter.

Container environment variables, serving from a subpath, and the files under `/config` are in
[Environment and files](environment.md).

## Settings keys (DB-backed; Settings UI or `PUT /api/settings`)

Every key has its own link: `#key-` followed by the key with dots as dashes, such as
`#key-requests-min-rating`.

### Connections

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-plex-url"></span><span id="key-plex-token"></span>`plex.url` / `plex.token` | none | Token is stored encrypted and redacted in the API. A URL and token that answer with a different machine id are refused (409). If you reinstalled or replaced Plex, [connect the replacement server](../guides/troubleshooting.md#you-reinstalled-or-replaced-plex). |
| <span id="key-tautulli-url"></span><span id="key-tautulli-apikey"></span>`tautulli.url` / `tautulli.apikey` | none | Optional. |
| <span id="key-tmdb-apikey"></span>`tmdb.apikey` | none | Required. Stored encrypted and redacted in the API. |
| <span id="key-trakt-client-id"></span>`trakt.client_id` | none | Trakt API key, required for the `trakt` source. Encrypted. Creating one needs a Trakt VIP subscription. |
| <span id="key-plex-timeout-s"></span>`plex.timeout_s` | `45` | Seconds to wait on a single Plex Media Server call before giving up and retrying. A big library's collection can take 15-20s to rebuild, so don't set it too low. Range 5-300. |
| <span id="key-plextv-throttle-s"></span>`plextv.throttle_s` | `0.0` | Minimum seconds between plex.tv writes. `0` is safe: Shortlist slows down when plex.tv asks it to. Range 0-60. |

### AI and web search

The optional AI model and the web search behind the `llm_web` source. See [AI web search](../guides/ai.md)
for what AI does and what it costs.
The `curator.*` keys are set on the **AI** card, and the search keys on the **AI web search** card. An
[AI plan](../guides/ai.md#use-an-ai-plan) is set up by signing in, with its model on the card. `PUT /api/settings`
can't do either of those.

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-curator-provider"></span>`curator.provider` | `none` | `anthropic`, `openai`, `openai_compatible` (any local or self-hosted OpenAI-API server), `google`, `plan` (the signed-in [AI plan](../guides/ai.md#use-an-ai-plan); 422 when none is signed in) or `none`. Signing in to a plan sets `plan` and clears the four `curator` keys for the model, AI-row model, API key and server address. |
| <span id="key-curator-api-key"></span><span id="key-curator-model"></span>`curator.api_key` / `curator.model` | none | Your own key, with a default model per provider. A plan uses neither. Optional for `openai_compatible`: a server on your own network needs none, a hosted gateway on the same API (ollama.com, OpenRouter) does. Changing the provider or server address clears the saved key, so enter the new one with it. |
| <span id="key-curator-agent-model"></span>`curator.agent_model` | none | The model for AI rows that make a new list on a schedule, and for Ask Shortlist. Empty uses `curator.model`; with Claude and that empty too, `claude-haiku-5-5`. A plan doesn't use it. |
| <span id="key-curator-image-model"></span>`curator.image_model` | none | The model that draws AI posters. Empty uses the built-in one: `gpt-image-2.5-flare` for OpenAI, `gemini-nano-banana-3` for Google. Google takes Gemini image models only. Clear it if you change provider, or if the model you set is retired. |
| <span id="key-curator-openai-base-url"></span>`curator.openai_base_url` | none | The URL of your local or self-hosted server (Ollama, llama.cpp, LM Studio, vLLM, LocalAI, OpenRouter). A bare host gains `/v1` automatically. Required with `openai_compatible`: a save that leaves it empty is refused. |
| <span id="key-llm-web-search-provider"></span>`llm_web.search_provider` | `native` | Which backend the `llm_web` source searches with, one of `native` (the provider's own web-search tool, Claude, GPT or Gemini only; Gemini answers without searching), `exa` (the hosted Exa search API), `searxng` (your own SearXNG, with no account, key or per-search bill) or `keenable` (the hosted Keenable search API, which works without a key; see `keenable.apikey`). Any external backend works with every provider, including a local model that can't search on its own. A named backend never falls back to another. |
| <span id="key-llm-web-instructions"></span>`llm_web.instructions` | `""` | Server-wide instructions for AI web search, up to 2000 characters. Empty means Shortlist's built-in guidance. A row can use it, add to it or replace it (see [AI instructions](../guides/rows/how-a-row-is-filled.md#ai-instructions)). `{count}`, `{year}` and `{last_year}` fill in; any other brace is sent as typed. Changing it rebuilds every row that uses it on its next run. |
| <span id="key-exa-apikey"></span>`exa.apikey` | none | Exa web-search API key. Powers the `llm_web` source for any provider (`searxng.url` and `keenable.apikey` are the alternatives; you need only one backend). Encrypted. |
| <span id="key-exa-search-type"></span>`exa.search_type` | `deep-lite` | How hard Exa works on each search: `instant`, `auto`, `deep-lite` or `deep`. `instant` and `auto` cost less and return fewer titles; `instant` also puts a release year on few of them, and Shortlist needs the year to look a title up. Searches are cached for 7 days and shared by everyone. A new depth applies from the next run. |
| <span id="key-searxng-url"></span>`searxng.url` | none | Address of your own [SearXNG](https://docs.searxng.org) instance, for example `http://your-host:8080`. Powers the `llm_web` source for any provider. SearXNG forwards each query to public search engines, so queries leave your network. Some engines block self-hosted instances; the **Test** button names them. Its JSON API must be enabled: add `json` to `search.formats` in SearXNG's `settings.yml` and restart, or it answers with a 403. A reverse-proxy subpath (`https://example.com/searxng`) is kept as given. |
| <span id="key-searxng-username"></span>`searxng.username` | none | Only if you keep SearXNG behind a reverse-proxy login. |
| <span id="key-searxng-password"></span>`searxng.password` | none | Password for that login. Encrypted. A `searxng.url` carrying `user:pass@` is rejected. |
| <span id="key-keenable-apikey"></span>`keenable.apikey` | none | Optional [Keenable](https://docs.keenable.ai) API key, used when `llm_web.search_provider` is `keenable`. Encrypted, never returned. Without a key, searches are limited to 1,000 an hour per IP address. Keenable logs each query and the IP address, with or without a key, and only an Enterprise zero-data-retention agreement changes that ([Keenable's data and privacy page](https://docs.keenable.ai/data-privacy)). Queries are built from watch history, so this discloses personal data. No usernames are sent. |

For Ollama, set `OLLAMA_CONTEXT_LENGTH=16384` or higher. See
[Ollama: raise the context window](../guides/ai.md#ollama-raise-the-context-window).

Web search cost follows the number of distinct recent watches across your people,
because a title many people watched is searched once for everyone. With Exa, SearXNG or Keenable set up, the
AI web search card in Settings shows "Last run: N web searches".

### Rows and recommendations

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-row-name-template"></span>`row.name_template` | `✨ {library_name} Picked for You` | `{library_name}` (the delivering library), `{top_seed}` and `{user}` placeholders. The default row's title: editing it renames every person's collection on Plex immediately. A title another row could also use in the same library is refused (422). |
| <span id="key-row-size"></span>`row.size` | `15` | Any whole number 5-40. Size per library: each library a row targets fills to this. A watchlist or requests row has [its own size](../guides/requests.md#how-many-titles-it-holds), up to 200. |
| <span id="key-row-user-name"></span>`row.user_name` | `shortlist` | What `{user}` is in row names, descriptions and posters: `username` or `shortlist`, as for `email.user_name`. A name typed under **Name they see** comes first. Changing it renames those rows on Plex. See [what people are called](../guides/people-and-sharing.md#what-people-are-called). |
| <span id="key-row-language"></span>`row.language` | `en` | **Language for row names** under Settings → Defaults: `en`, `da`, `de`, `es`, `fr`, `it`, `nl`, `no`, `pl`, `pt-BR` or `sv`. What rows are named in, whether ready-made or written by AI, and what `{season}` says for built-in and ready-made seasons. Changing it renames the rows and seasons that still have a name Shortlist gave them, `row.name_template` included. Refused with 422 when a season's name in it is already another season's, or would title a row like another row. See [Row names in your language](../guides/rows.md#row-names-in-your-language). |
| <span id="key-rows-suggest-enabled"></span>`rows.suggest_enabled` | `true` | **Weekly suggestions** under Settings → System. See [Suggestions](../guides/rows.md#suggestions). |
| <span id="key-rows-manage-shelf-order"></span>`rows.manage_shelf_order` | `true` | Whether Shortlist sets the Recommended shelf order. `true` applies each row's placement at the end of every run. `false` leaves the order to a tool such as Agregarr or Kometa, and new rows start at the bottom. |
| <span id="key-recommendations-watched-pct"></span>`recommendations.watched_pct` | `0.0` | Maximum share of a row that may be already-finished titles (0 = all fresh, 1 = no limit). Above 0, the titles a row's suggestions start from are still left out. Per-row overridable. Titles only marked watched count. See [Watched titles](concepts.md#watched-titles-and-why-one-can-still-be-recommended). |
| <span id="key-recommendations-refresh-days"></span>`recommendations.refresh_days` | `8` | Refresh cadence in days, from 0 to 365: 0 = frozen once built, 1 = rebuild every night, N = every N days. A rebuild keeps the strongest two thirds and swaps the rest. Other nights nothing is written to Plex. Per-row overridable. A row whose name uses `{top_seed}`, or that cycles its seed, always rebuilds nightly, and the editor hides the control for it. |
| <span id="key-recommendations-idle-hold-days"></span>`recommendations.idle_hold_days` | `0` | Days a row waits when its owner has watched nothing since it was built. `0` is off. Set to N and a row due to rebuild is left alone until they watch something or the row is N days old. It must be higher than the row's effective `recommendations.refresh_days` to do anything. Any hold above 1 day works on a `{top_seed}` row. Per-row overridable. A settings change (including a blocked seed) ends the hold early, and so does a moved seed on a `{top_seed}` row. It does not apply to a row that cycles its seed (`seed_window > 1`) or to a shared row. It saves Plex writes, not AI tokens. |
| <span id="key-recommendations-recency"></span>`recommendations.recency` | `0.5` | How much a title's release date counts when ranking, from -1 to 1. 0 ignores age. 1 halves a title's weight for every 8 years of age (0.5 is every 16). A negative value leans older: older titles gain a bounded boost of `1 + 0.5 × strength × (1 − e^(−age/40 years))`, never more than +50%. To exclude by age, use a row's `min_year` and `max_year`. A show's age is its first-air year. Per-row overridable. |
| <span id="key-recommendations-genre-avoidance"></span>`recommendations.genre_avoidance` | `0.0` | How much ranking lowers titles in genres a person watches less often than your libraries offer them, from 0 (off) to 1. |
| <span id="key-recommendations-franchise"></span>`recommendations.franchise` | `0.0` | How strongly ranking lifts a film in the same TMDB collection as one the person watched, from 0 (off) to 1. |
| <span id="key-recommendations-cast"></span>`recommendations.cast` | `0.0` | How strongly shared cast members lift a title in the ranking, from 0 (off) to 1. |
| <span id="key-recommendations-recent-count"></span>`recommendations.recent_count` | `10` | How many of a person's most recent watches the `llm_web` source searches per row (1-25) with Exa, SearXNG or Keenable. No effect with the AI provider's own search. Overridable per row and per person on a row (User → Rows). |
| <span id="key-recommendations-favourite-count"></span>`recommendations.favourite_count` | `0` | How many long-time favourites (0-10) the AI web search also draws on: films watched twice or more, shows finished or with 20+ episodes watched, and anything rated 4 stars or more, strongest first. Counted from any time and fixed week to week. `0` adds none. Overridable per row and per person on a row, like `recent_count`. Settings shows presets: Recent only (0/0), A little older (3/3), Balanced (6/6), Deep (10/10), or Custom. Costs nothing extra with the AI's own search, and one more search each with Exa, SearXNG or Keenable. |
| <span id="key-recommendations-older-count"></span>`recommendations.older_count` | `0` | How many older watches (0-10) the AI web search also draws on: titles from before the recent ones that are not favourites, not rated low, not blocked, and not shows they dropped early. One is taken from each part of their history, and a new set rotates in each week. `0` adds none. Overridable per row and per person on a row. Costs the same as `favourite_count`. |
| <span id="key-recommendations-older-lookback-years"></span>`recommendations.older_lookback_years` | `0` | How far back older watches may reach: `0` for any time, or `5`, `3` or `1` years. Server-wide only. Favourites always count from any time. |
| <span id="key-recommendations-max-seeds"></span>`recommendations.max_seeds` | `30` | How many of a person's watched titles every discovery source (not only `llm_web`) searches from. Fewer gives a tighter row about a couple of things; more gives broader coverage of their taste. Minimum 5 globally (5-100); rows can go down to 1 (1-100), which a `{top_seed}` row wants. |
| <span id="key-recommendations-min-history"></span>`recommendations.min_history` | `10` | How many titles someone must have watched before Shortlist recommends from their taste (1-100). Below it they are a cold start and get what `recommendations.cold_start` says. |
| <span id="key-recommendations-cold-start"></span>`recommendations.cold_start` | `popular` | What a cold-start person gets. `popular` is a row of the server's highest-rated titles. `skip` builds no row for them and removes any row they already have. Overridable per row. A `{top_seed}` row is not built for a cold-start person either way unless it has a `fallback_name`, because it still needs a title. |
| <span id="key-recommendations-rating-source"></span>`recommendations.rating_source` | `tmdb` | Whose score a row ordered by **Highest rated** sorts on. `tmdb` is already on every candidate and costs no lookups. `imdb`, `trakt`, `tomatoes` and `metacritic` come from MDBList (one cached lookup per title, shared by every row and person) and need `requests.mdblist.apikey`. Without a key, over the daily quota or with MDBList unreachable, the row is ordered by TMDB. A row Plex sorts uses Plex's own audience rating instead (see [Who sorts this row](../guides/rows/how-a-row-is-filled.md#who-sorts-this-row)). |
| <span id="key-candidates-sources"></span>`candidates.sources` | `["tmdb_similar","tmdb_discover","library_similar"]` | Sources to pool: `tmdb_similar`, `tmdb_discover`, `library_similar` ([Similar titles in your library](../guides/title-sources.md#from-your-library)), `trakt`, `llm_web`, `ai_similar` (AI names similar titles, off by default). Each enabled source gets a fair share of the pooled candidates. A row can override this with `collections.candidate_sources` (`[]` inherits). |
| <span id="key-library-similarity"></span>`library.similarity` | `true` | **Compare titles by what they are about**, worked out on your server. Off: nothing is read, `library_similar` is unavailable, and other features match words. See [Similar titles in your library](../guides/title-sources.md#from-your-library). |
| <span id="key-library-ai-search"></span>`library.ai_search` | `false` | **Let your AI help with Library searches**. Your AI is sent what you type, the filters you set, and the names of your genres and countries, not your titles. See [Search with your AI](../guides/title-sources.md#search-with-your-ai). |
| <span id="key-recommendations-blocked-shared-seeds"></span>`recommendations.blocked_shared_seeds` | `[]` | TMDB ids kept out of every shared row. A bare id blocks the movie and the show with that number; `{"tmdb_id": 1399, "media_type": "show"}` blocks only that one. Separate from each person's own blocked seeds. |
| <span id="key-recommendations-use-plex-ratings"></span>`recommendations.use_plex_ratings` | `true` | When on, a title someone rated low in Plex stops being used to find similar things for them. Never applied to a shared row. If an account's ratings are mostly fractional (written by a tool such as Kometa), all of them are ignored. |
| <span id="key-recommendations-dislike-threshold"></span>`recommendations.dislike_threshold` | `2.0` | The 0-10 Plex rating at or below which a title counts as disliked, inclusive. 2 is one star, which is also where a thumbs-down lands. Range 0-6. |

### People

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-users-auto-enable"></span>`users.auto_enable` | `false` | **Turn new people on automatically**, on the Users page. When on, someone who joins your Plex server afterwards is switched on, unless Plex restricts their account. People already listed are not changed. See [Turn new people on automatically](../guides/people-and-sharing.md#turn-new-people-on-automatically). |

### Privacy

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-privacy-hide-shared-from-disabled"></span>`privacy.hide_shared_from_disabled` | `true` | When on, disabling a person hides every shared row from them too, even public "Popular on this server" rows, so a disabled person sees nothing from Shortlist. When off, disabled people still see public shared rows like any account with library access. Changing it, or re-enabling someone, rewrites the share filters immediately. |
| <span id="key-privacy-group-labels"></span>`privacy.group_labels` | `auto` | `auto` keeps each account's share filter short with group exclusions instead of one per person. `off` goes back to one exclusion per person. Changing it queues a share-filter rewrite for every account. See [Group labels](concepts.md#group-labels). |

### Requests

Radarr, Sonarr and Overseerr requests. Rows can override most of these; see
[Per-row request overrides](#per-row-request-overrides).

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-requests-enabled"></span>`requests.enabled` | `false` | Ask Radarr and Sonarr for picks the library lacks. |
| <span id="key-requests-target"></span>`requests.target` | `arr` | Where a request is filed. `arr` posts to Radarr and Sonarr directly. `overseerr` files a request in Overseerr, Jellyseerr or Seerr and lets it drive them. On the `overseerr` route the Radarr and Sonarr targets and every per-row quality-profile and root-folder override are ignored, but `requests.sonarr.monitor` still applies. |
| <span id="key-requests-overseerr-url"></span><span id="key-requests-overseerr-apikey"></span>`requests.overseerr.url` / `.apikey` | none | Overseerr, Jellyseerr or Seerr (all share the `/api/v1` API). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-overseerr-request-as-user-id"></span>`requests.overseerr.request_as_user_id` | `0` | Which Overseerr account requests are filed as. The picker lists every account, local ones first and people after, with whether each auto-approves. A person's account puts their name on every request and spends their quota. `0` files as the API key's own account, normally an admin, so requests auto-approve and go straight to Radarr and Sonarr. Use an account without auto-approve to add an approval step inside Overseerr. |
| <span id="key-requests-radarr-url"></span><span id="key-requests-radarr-apikey"></span>`requests.radarr.url` / `.apikey` | none | Radarr (movies). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-radarr-quality-profile-id"></span><span id="key-requests-radarr-root-folder"></span>`requests.radarr.quality_profile_id` / `.root_folder` | `0` / none | Picked from dropdowns in the UI, fetched from Radarr. |
| <span id="key-requests-sonarr-url"></span><span id="key-requests-sonarr-apikey"></span>`requests.sonarr.url` / `.apikey` | none | Sonarr (shows). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-sonarr-quality-profile-id"></span><span id="key-requests-sonarr-root-folder"></span>`requests.sonarr.quality_profile_id` / `.root_folder` | `0` / none | Picked from dropdowns in the UI, fetched from Sonarr. |
| <span id="key-requests-sonarr-monitor"></span>`requests.sonarr.monitor` | `all` | How much of a show a request takes, on both routes: `all`, `firstSeason`, `lastSeason`, `pilot` or `none`. `all` takes the whole back catalogue. `firstSeason` and `lastSeason` take `requests.season_count` seasons from the start or the end. `pilot` and `none` (add unmonitored) are Sonarr-only: via Overseerr a show set to one is not sent and waits on the Requests page with the reason. Only `all` picks up new seasons as they air. Applies only to shows Sonarr doesn't already track. |
| <span id="key-requests-season-count"></span>`requests.season_count` | `1` | How many seasons `firstSeason` and `lastSeason` take, 1-99. Ignored by every other mode. Via Overseerr the season numbers come from TMDB (specials and empty seasons excluded; `lastSeason` skips the newest seasons if they have not started airing) and are sent as a list. Via Sonarr they are marked on the series itself, and `lastSeason` also skips them by TMDB's air dates when TMDB and Sonarr list the same seasons. |
| <span id="key-requests-rating-source"></span>`requests.rating_source` | `tmdb` | `tmdb` (no setup), `imdb`, `trakt`, `tomatoes` (Rotten Tomatoes) or `metacritic`. Non-TMDB sources come from MDBList, on a 0-10 scale. |
| <span id="key-requests-mdblist-apikey"></span>`requests.mdblist.apikey` | none | Free MDBList key, required for any non-TMDB rating source and for the scores of titles to request in [emails](../guides/requests.md#choose-whats-in-it). Encrypted. One lookup returns every source and is cached 7 days. On a 429 (daily cap) the rating gate falls back to TMDB and the owner is notified. When MDBList can't be reached, titles it hasn't already rated are not requested, nothing is rated from TMDB instead, and the owner is notified. |
| <span id="key-requests-min-rating"></span>`requests.min_rating` | `7.0` | Score floor (0-10) on the chosen source. |
| <span id="key-requests-language-mode"></span>`requests.language_mode` | `any` | How a title's original language is treated. `any` is one rating for everything. `prefer`: other languages must clear `requests.min_rating_other` to auto-send, and below it they wait on the Requests page. `only`: other languages are never requested, and those titles are dropped. |
| <span id="key-requests-preferred-languages"></span>`requests.preferred_languages` | `["en"]` | ISO 639-1 codes counted as preferred (TMDB's `original_language`). Not read while the mode is `any`. An empty list in `only` mode requests nothing. A title whose language is unknown (only a non-TMDB source such as Trakt produces one) counts as preferred. |
| <span id="key-requests-min-rating-other"></span>`requests.min_rating_other` | unset | Auto-send floor for a title not in a preferred language, when the mode is `prefer`. Unset (`null`) follows `requests.min_rating` + 1.5, so a 6.0 server starts at 7.5 and an 8.0 server at 9.5. Set a number to pin it. `0` lets every title through. |
| <span id="key-requests-display-language"></span>`requests.display_language` | `en-US` | Language of the title, description and poster on the Requests page, as a language and region code such as `de-DE` or `pt-BR`. English where TMDB has nothing in that language, from any region. Display only: it changes nothing about what is requested or matched. See [Requests](../guides/requests.md#show-requests-in-your-language). |
| <span id="key-requests-min-votes"></span>`requests.min_votes` | `100` | Vote-count floor on the chosen source. |
| <span id="key-requests-min-demand"></span>`requests.min_demand` | `1` | Request only titles wanted by at least N distinct people within one row. Counted per row, so a title one person wants in three rows counts 1 in each. |
| <span id="key-requests-min-year"></span>`requests.min_year` | `0` | `0` is no lower bound; otherwise request only titles from this year or later (a show is judged by its first-air year). |
| <span id="key-requests-max-year"></span>`requests.max_year` | `0` | `0` is no upper bound; otherwise request only titles from this year or earlier. With `min_year` this forms a release-year window. A candidate with no known year is excluded whenever either bound is set. |
| <span id="key-requests-max-per-run"></span>`requests.max_per_run` | `5` | Hard cap on titles auto-requested per run, both apps. When `requests.rating_source` is not `tmdb`, it also sets the run's [MDBList lookup budget](../guides/requests.md#nothing-is-being-requested-at-all), so raising it lets a run rate more titles. |
| <span id="key-requests-watchlist-mode"></span>`requests.watchlist_mode` | `off` | What happens to a title on someone's Plex Watchlist that your libraries don't have. `off` does nothing, `wait` adds it to Requests, `send_suggested` also sends it if Shortlist suggested it in the picks email or the Titles to ask for row, to them or to anyone else before they added it, `send_all` sends it. Titles already on a Watchlist when you turn this on or change it always wait for you. See [Titles from Plex Watchlists](../guides/requests.md#titles-from-plex-watchlists). |
| <span id="key-requests-watchlist-weekly"></span>`requests.watchlist_weekly` | `5` | The most Watchlist titles sent for one person in seven days (1 to 50). The rest wait. |
| <span id="key-requests-auto-send"></span>`requests.auto_send` | `true` | `false` queues every qualifying title for manual sending, except from a row with its own `req_auto_send` on. |
| <span id="key-requests-hold-genres"></span>`requests.hold_genres` | `[]` | TMDB movie genre ids never requested automatically. A movie in any of them waits on the Requests page and is not shown to anyone in the row or the email. Sending it yourself still works. |
| <span id="key-requests-hold-tags"></span>`requests.hold_tags` | `{}` | TMDB tag ids mapped to their names, for example `{"156205": "concert film"}`. A movie carrying any of them waits on the Requests page and is not shown to anyone. If TMDB can't say which tags a movie has, it can be shown, and it is checked again before it is sent. |
| <span id="key-requests-hold-except-companies"></span>`requests.hold_except_companies` | `{}` | TMDB company ids mapped to their names, for example `{"41077": "A24"}`. A movie the hold genres or tags match is still sent automatically when one of these is among its production companies. |
| <span id="key-requests-hold-except-min-rating"></span>`requests.hold_except_min_rating` | `null` | A movie the hold genres or tags match is still sent automatically when rated at least this on `requests.rating_source`. `null` is off. |
| <span id="key-requests-hold-show-genres"></span>`requests.hold_show_genres` | `[]` | TMDB TV genre ids (for example `10764`, Reality) never requested automatically. A show in any of them waits on the Requests page and is not shown to anyone. |
| <span id="key-requests-hold-show-tags"></span>`requests.hold_show_tags` | `{}` | TMDB tag ids mapped to their names, for example `{"210024": "anime"}`. A show carrying any of them waits on the Requests page and is not shown to anyone. |
| <span id="key-requests-hold-show-except-companies"></span>`requests.hold_show_except_companies` | `{}` | Like `requests.hold_except_companies`, for shows. Matches a show's production companies. |
| <span id="key-requests-hold-show-except-min-rating"></span>`requests.hold_show_except_min_rating` | `null` | Like `requests.hold_except_min_rating`, for shows. |
| <span id="key-requests-auto-min-demand"></span>`requests.auto_min_demand` | `3` | Auto-send only titles wanted by at least N distinct people within one row (see `requests.min_demand`). A title sent from a Plex Watchlist isn't held to this. |
| <span id="key-requests-auto-min-rating"></span>`requests.auto_min_rating` | `8.0` | ...and rated at least this on the chosen source. The rest are queued. A title sent from a Plex Watchlist isn't held to this. |
| <span id="key-requests-tag"></span>`requests.tag` | `shortlist` | Global tag on every requested title, created in the app. `""` means no tag. Arr route only: Overseerr's request carries no tags, so neither this nor `requests.auto_user_tag` travels that route, and the `request_as_user_id` account is the attribution instead. |
| <span id="key-requests-auto-user-tag"></span>`requests.auto_user_tag` | `false` | Also tag each requested title with the wanting person's slug, so the Arr shows who it was added for. A person's own `request_tag` replaces the slug, and a row may override this either way (`req_auto_user_tag`). See [Requests](../guides/requests.md). |

### Email

The picks email sends each person a few titles they'd like. See [Email people their picks](../guides/requests.md#email-people-their-picks). The `email.asked_*` and `email.arrived_*` settings are for the [two emails about a request](../guides/requests.md#email-people-about-their-requests). The assistant can read these settings but not change them.

| Key | Default | Meaning |
| --- | --- | --- |
| <span id="key-email-enabled"></span>`email.enabled` | `false` | **Send people the email**. Needs a connected email account and at least one title. With titles to request, it also needs `requests.enabled`, and either `requests.watchlist_mode` or `email.overseerr_url`, whichever `email.request_in` uses. |
| <span id="key-email-provider"></span>`email.provider` | `""` | `gmail`, `yahoo`, `icloud`, `aol` or `other`. Set when you [connect an account](../guides/requests.md#connect-an-email-account). The first four use their own server, port and encryption. |
| <span id="key-email-server"></span>`email.server` | `""` | The mail server's name or IP address, without a port. |
| <span id="key-email-port"></span>`email.port` | `587` | The mail server's port. |
| <span id="key-email-security"></span>`email.security` | `starttls` | `starttls`, `tls` or `none`. `none` sends the password and every address unencrypted. |
| <span id="key-email-username"></span>`email.username` | `""` | The user name the mail server asks for. Blank sends without signing in. |
| <span id="key-email-password"></span>`email.password` | `""` | Stored encrypted. It is cleared if you change the provider, or an `other` account's server, port or encryption, without entering it again. |
| <span id="key-email-from-name"></span>`email.from_name` | `""` | The name the email comes from. Empty uses your Plex server's name. |
| <span id="key-email-from-address"></span>`email.from_address` | `""` | The address it comes from. Replies and requests to stop go here. |
| <span id="key-email-subject"></span>`email.subject` | `""` | Your own subject, one line of up to 150 characters. `{user}` becomes what the email calls the person, `{title}` their first pick, `{titles}` their picks, `{date}` the day it is sent (Jan 8) and `{month}` its month (January). Empty writes one from the titles. |
| <span id="key-email-heading"></span>`email.heading` | `""` | **Headline**: the line at the top, one line of up to 150 characters. Takes the same names in braces as the subject. Empty uses the standard one. |
| <span id="key-email-inbox-line"></span>`email.inbox_line` | `""` | **Inbox line**: what an inbox shows after the subject, one line of up to 150 characters. Takes the same names in braces as the subject. Empty shows the start of the email. |
| <span id="key-email-note"></span>`email.note` | `""` | Your own message, up to 1500 characters, at the top. It takes the same names in braces as the subject, and [formatting](../guides/requests.md#write-your-own-words). |
| <span id="key-email-standard-words"></span>`email.standard_words` | `true` | **Use standard words for empty boxes**. `false` leaves out the opening line that counts the titles, and writes nothing for `email.ready_text` and `email.intro` while they are empty. |
| <span id="key-email-ready-text"></span>`email.ready_text` | `""` | **How to watch**: your own words above the titles ready to watch, up to 600 characters, with the same names and formatting. Empty uses the standard words. With no titles to request it follows the opening line. Left out of an email with no titles ready to watch. |
| <span id="key-email-intro"></span>`email.intro` | `""` | **How to ask**: how to ask for a title in your own words, up to 600 characters. Empty uses the standard words. Left out of an email with no titles to request. It takes the same names and formatting. |
| <span id="key-email-closing"></span>`email.closing` | `""` | **Closing line**: your own words under the titles, up to 1500 characters, with the same names and formatting. |
| <span id="key-email-template-mode"></span>`email.template_mode` | `standard` | `standard` or `own`. `own` draws the picks email from `email.template`, which must not be empty. The plain-text copy and the subject stay as they are. |
| <span id="key-email-template"></span>`email.template` | `""` | Your own HTML template, up to 100,000 characters. A save is refused while it has a mistake. The last 10 templates you replaced are kept. |
| <span id="key-email-style"></span>`email.style` | `light` | **Style**: `light` or `dark`. |
| <span id="key-email-button-color"></span>`email.button_color` | `""` | **Watch button** colour, as `#rrggbb`, such as `#d92b40`. Empty uses the standard amber. |
| <span id="key-email-request-button-color"></span>`email.request_button_color` | `""` | **Request button** colour, as `#rrggbb`, for the button on a title to request. Empty uses the standard one. |
| <span id="key-email-imdb-links"></span>`email.imdb_links` | `true` | **Scores and links**. `false` leaves out each title's IMDb and Rotten Tomatoes scores and the links to them. |
| <span id="key-email-image-position"></span>`email.image_position` | `full` | **Where the image sits**: `full` is a banner across the top. `left`, `center` and `right` show it as a logo. It applies once you have added an image. |
| <span id="key-email-image-url"></span>`email.image_url` | `""` | **Web address of this image**: where the image you uploaded is also online, `https` only. The email then links to it, as it does to the posters. Empty puts the image inside each email, which some mail apps show late. Replacing or removing the image clears it. |
| <span id="key-email-public-url"></span>`email.public_url` | `""` | **Web address of Shortlist**, an `http` or `https` address, with its base path if it has one. With it, each email has a link that [stops them](../guides/requests.md#let-people-stop-the-emails-themselves). |
| <span id="key-email-when"></span>`email.when` | `weekly` | `weekly` or `fortnightly` (every 2 weeks) on `email.day`, `monthly` on the first, or `custom`, when `email.send_cron` alone decides, at most once a week. |
| <span id="key-email-day"></span>`email.day` | `4` | The day for a weekly or two-weekly email. Monday is 0, so 4 is Friday. |
| <span id="key-email-audience"></span>`email.audience` | `nobody` | `nobody`, `chosen` (only people switched on from their page) or `everyone` enabled in Shortlist except those switched off on their page. |
| <span id="key-email-user-name"></span>`email.user_name` | `username` | What all three emails call people: `username` (their Plex username) or `shortlist` (the name you see in Shortlist). A name typed under **Name they see** comes first. See [what people are called](../guides/people-and-sharing.md#what-people-are-called). |
| <span id="key-email-media"></span>`email.media` | `both` | **Movies or shows**: `both`, `movie` or `show`. |
| <span id="key-email-one-of-each"></span>`email.one_of_each` | `false` | **At least one of each**: with `email.media` at `both`, a part of two or more titles that would be all movies or all shows swaps its last one for the other kind, when the person has one. |
| <span id="key-email-descriptions"></span>`email.descriptions` | `false` | **What it's about**: a sentence or two about each title, from your library for a title ready to watch and from TMDB for one to request. |
| <span id="key-email-kind-labels"></span>`email.kind_labels` | `false` | **Movie or Show label**: each title says **Movie** or **Show**, in an email that holds both. |
| <span id="key-email-reasons"></span>`email.reasons` | `true` | **Why it was picked**: each title says why. |
| <span id="key-email-genres"></span>`email.genres` | `true` | **Genres**: each title shows its genres. |
| <span id="key-email-ready-heading"></span>`email.ready_heading` | `""` | **Section title** over titles ready to watch, one line of up to 60 characters. Empty uses "Ready to watch", shown only when the email has both parts. |
| <span id="key-email-ready-button"></span>`email.ready_button` | `""` | **Button** on a title ready to watch, one line of up to 60 characters. Empty uses "Watch on Plex". |
| <span id="key-email-ask-heading"></span>`email.ask_heading` | `""` | **Section title** over titles to request, one line of up to 60 characters. Empty uses "Request these" or "Request this one", shown only when the email has both parts. |
| <span id="key-email-ask-button"></span>`email.ask_button` | `""` | **Button** on a title to request, one line of up to 60 characters. Empty uses "Open in Plex", or "Request it" for Overseerr. |
| <span id="key-email-skip-quiet"></span>`email.skip_quiet` | `false` | **Skip people who have gone quiet**: the schedule leaves out anyone who has watched nothing since the day of their last email. **Send now…** ignores it. |
| <span id="key-email-on-request"></span>`email.on_request` | `false` | **Email people when we get their request**. Tells someone their Watchlist title was asked for. Works with a connected email account, whatever `email.enabled` says. Not sent while requests or `requests.watchlist_mode` are off. |
| <span id="key-email-on-ready"></span>`email.on_ready` | `false` | **Email them when it's ready to watch**. Tells someone a title on their Watchlist is in a library they can open. Works with a connected email account, whatever `email.enabled` says. |
| <span id="key-email-asked-subject"></span>`email.asked_subject` | `""` | **Subject** of the **We got your request** email, one line of up to 150 characters. Empty uses the standard one. It takes the same names in braces as `email.subject`; `{title}` is the title, or the first of several. |
| <span id="key-email-asked-heading"></span>`email.asked_heading` | `""` | **Headline** of that email, one line of up to 150 characters, with the same names. Empty uses the standard one. |
| <span id="key-email-asked-note"></span>`email.asked_note` | `""` | **Your message** at the top of that email, up to 1500 characters, with the same names and [formatting](../guides/requests.md#write-your-own-words). |
| <span id="key-email-asked-text"></span>`email.asked_text` | `""` | **What happens next**: replaces the standard lines under the headline, including the one that promises a second email, up to 600 characters, with the same names and formatting. Empty uses the standard words. |
| <span id="key-email-asked-closing"></span>`email.asked_closing` | `""` | **Closing line** of that email, up to 1500 characters, with the same names and formatting. |
| <span id="key-email-asked-template-mode"></span>`email.asked_template_mode` | `standard` | `standard` or `own`. `own` draws that email from `email.asked_template`, which must not be empty. |
| <span id="key-email-asked-template"></span>`email.asked_template` | `""` | Your own HTML template for that email, up to 100,000 characters. A save is refused while it has a mistake. The last 10 you replaced are kept. |
| <span id="key-email-arrived-subject"></span>`email.arrived_subject` | `""` | **Subject** of the **Ready to watch** email, one line of up to 150 characters. Empty uses the standard one. It takes the same names in braces as `email.subject`; `{title}` is the title, or the first of several. |
| <span id="key-email-arrived-heading"></span>`email.arrived_heading` | `""` | **Headline** of that email, one line of up to 150 characters, with the same names. Empty uses the standard one. |
| <span id="key-email-arrived-note"></span>`email.arrived_note` | `""` | **Your message** at the top of that email, up to 1500 characters, with the same names and [formatting](../guides/requests.md#write-your-own-words). |
| <span id="key-email-arrived-text"></span>`email.arrived_text` | `""` | **What it says**: replaces the line that says where the title came from, up to 600 characters, with the same names and formatting. Empty uses the standard words. |
| <span id="key-email-arrived-button"></span>`email.arrived_button` | `""` | **Button** in that email, one line of up to 60 characters. Empty uses `email.ready_button`, or "Watch on Plex" when that is empty too. |
| <span id="key-email-arrived-closing"></span>`email.arrived_closing` | `""` | **Closing line** of that email, up to 1500 characters, with the same names and formatting. |
| <span id="key-email-arrived-template-mode"></span>`email.arrived_template_mode` | `standard` | `standard` or `own`. `own` draws that email from `email.arrived_template`, which must not be empty. |
| <span id="key-email-arrived-template"></span>`email.arrived_template` | `""` | Your own HTML template for that email, up to 100,000 characters. A save is refused while it has a mistake. The last 10 you replaced are kept. |
| <span id="key-email-ready-count"></span>`email.ready_count` | `0` | **Titles ready to watch**: the most to take from the person's own rows. 0, 1, 2, 3, 5 or 8. |
| <span id="key-email-count"></span>`email.count` | `3` | **Titles to request**: the most your server doesn't have. 0, 1, 2, 3, 5 or 8. |
| <span id="key-email-request-in"></span>`email.request_in` | `plex` | **How they request one**: `plex` opens the title's Plex page, to add to a Watchlist. `overseerr` opens it in Overseerr. |
| <span id="key-email-overseerr-url"></span>`email.overseerr_url` | `""` | **Web address of Overseerr**, the one people open it at, with its base path if it has one. Jellyseerr and Seerr work too. |

### Titles to ask for

The words on the clips of [**Titles to ask for** rows](../guides/requests.md#show-them-in-plex). Turn the row on and
off under Settings → Requests → Titles to ask for. The assistant can read these settings but not change them.

| Key | Default | Meaning |
| --- | --- | --- |
| <span id="key-trailers-clip-heading"></span>`trailers.clip_heading` | `""` | The first line the clip shows, up to 60 characters. Empty is "Not on this server yet". |
| <span id="key-trailers-clip-line"></span>`trailers.clip_line` | `""` | The line under it, up to 120 characters. Empty is "Add it to your Watchlist to ask for it". |

### Notifications

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-notify-webhook-enabled"></span>`notify.webhook.enabled` | `false` | Send alerts to a webhook. |
| <span id="key-notify-webhook-url"></span>`notify.webhook.url` | none | The webhook address. Secret: encrypted at rest, shown as dots. |
| <span id="key-notify-webhook-events"></span>`notify.webhook.events` | `["run.partial", "run.failed", "privacy.exposure"]` | Which events are sent: `run.started`, `run.finished`, `run.partial`, `run.failed`, `run.stopped`, `job.started`, `job.finished`, `job.failed`, `job.skipped`, `privacy.exposure`, `person.joined`, `requests.waiting`, `update.available`. See [Outgoing notifications](api.md#outgoing-notifications). |
| <span id="key-notify-webhook-auth-header-name"></span>`notify.webhook.auth_header_name` | `Authorization` | The header the value below is sent in. Blank sends no header. |
| <span id="key-notify-webhook-auth-header-value"></span>`notify.webhook.auth_header_value` | none | Optional key sent with every webhook POST, for example `Bearer …`. Secret: encrypted at rest, shown as dots. |

### Schedules

Cron expressions for the background jobs. Empty means the default shown, except for `sync.check_cron` and
`themes.rotate_cron`, where a stored empty string turns the job off (see
[Resetting a schedule](#resetting-a-schedule)). See [Schedules](../guides/schedules.md).

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-sync-watch-cron"></span>`sync.watch_cron` | `""` (daily 04:17) | Watch-history sync schedule. Set from the job's frequency picker on the Jobs page. |
| <span id="key-sync-users-cron"></span>`sync.users_cron` | `""` (daily 04:47) | User-list sync schedule. |
| <span id="key-privacy-sync-cron"></span>`privacy.sync_cron` | `""` (every 30 minutes) | The privacy sync: a re-merge of every account's share filter, which also picks up accounts newly shared with the server. It builds, delivers and promotes nothing, so it can only make the server more private. |
| <span id="key-rows-visibility-cron"></span>`rows.visibility_cron` | `""` (daily 00:00) | Applies each row's day schedule (`collections.show_days`) and seasons (`collections.seasons`). It runs at midnight so a row changes on the day it should. It does nothing when no row narrows its days and no seasonal row has opened or closed a season in the last seven nights. |
| <span id="key-sync-check-cron"></span>`sync.check_cron` | `""` (daily 05:45) | The drift check. It writes corrections to Plex, so it can be switched off: **Off** in its frequency picker (Jobs → Check and fix rows on Plex) stores an empty value that the scheduler reads as "off". See [Resetting a schedule](#resetting-a-schedule). Its picker reads the effective cron from `GET /api/schedule`, because `GET /api/settings` can't tell the two apart. The **Built-in (05:45)** chip saves `null`, which deletes the stored value so the job inherits the default again. |
| <span id="key-maintenance-prune-cron"></span>`maintenance.prune_cron` | `""` (daily 06:15) | The retention prune: applies `runs.retention` and `events.retention`, trims play history and drops expired cache rows. It is also queued after every run; this schedule covers a server with no runs, for example when every row has no cron or **Pause all people** is on. Local database housekeeping. Nothing on Plex changes. |
| <span id="key-email-send-cron"></span>`email.send_cron` | `""` (daily at 06:00) | **Send the picks email**. **Time** or **Custom** under Settings → Requests → Email sets it. Unless `email.when` is `custom`, it sends only on the chosen day. With `custom`, a schedule that fires more than once a week is refused. |
| <span id="key-watchlists-read-cron"></span>`watchlists.read_cron` | `""` (every 30 minutes) | **Read Plex Watchlists**. It reads nothing unless a row or `requests.watchlist_mode` needs it. |
| <span id="key-trailers-prepare-cron"></span>`trailers.prepare_cron` | `0 2 * * *` (daily at 02:00) | **Choose titles to ask for**, then **Make clips**. While the [Titles to ask for row](../guides/requests.md#show-them-in-plex) is off, it only deletes clips Shortlist wrote. |
| <span id="key-rows-suggest-cron"></span>`rows.suggest_cron` | `""` (Mondays at 06:00) | **Suggest changes to rows**. It does nothing while `rows.suggest_enabled` is off. |
| <span id="key-library-index-cron"></span>`library.index_cron` | `25 */6 * * *` (every 6 hours) | **Index your libraries**. Catches library changes that live updates missed, and lists every library in full once a day. Reads Plex only. |
| <span id="key-themes-rotate-cron"></span>`themes.rotate_cron` | `""` (daily 01:30) | **Pick new row themes**: for every AI row set to Explore, moves each person to their next theme when the current one has run its course, and writes the following theme a day early. It also makes a new list for each scheduled-list AI row that is due. Asks your AI provider only when a theme is needed. Changes nothing on Plex; a row picks up its new theme the next time it builds. Like `sync.check_cron`, it can be switched off (Jobs → Pick new row themes → **Off**), and **Built-in** deletes the stored value. |

### System

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-log-level"></span>`log.level` | `DEBUG` | Container log verbosity: `ERROR`, `WARNING`, `INFO`, `DEBUG` or `TRACE`. DEBUG narrates a run in full: per-source candidate counts, AI calls with timing and tokens, cache hits and throttle waits. TRACE adds full AI prompts. INFO trims to stage narration. Applied live. TRACE reaches the container log only; the in-app Logs view has no TRACE filter. |
| <span id="key-run-concurrency"></span>`run.concurrency` | `4` | **People at once**: how many people's rows are built at the same time (1-16). Lower it if runs report that Plex is slow to answer. Only history, candidate and AI reads overlap; every Plex and plex.tv write stays serial. 1 runs people one at a time. |
| <span id="key-runs-retention"></span>`runs.retention` | `3` | Months of run history to keep. After each run, anything older is deleted (runs, per-person traces, activity logs and finished background jobs; the newest job of each kind is kept). Picks and current delivery records are kept, so watched-pick counts, watch tracking and Plex row cleanup continue. Play history (every account's plays) is kept for this long or six months, whichever is longer. `0` keeps run history for ever, and play history for six months. |
| <span id="key-events-retention"></span>`events.retention` | `0` (forever) | Months of the audit trail (`events`) to keep (0-24). `0` never prunes. Set from Settings → System → "Change log kept". |
| <span id="key-jobs-max-parallel-readonly"></span>`jobs.max_parallel_readonly` | `3` | How many background jobs that write nothing to Plex or plex.tv may run at once (1-8), for example a backup or a webhook alert. Jobs that do write are always exclusive and never overlap a run; `sync.users` is one, because it renames collections. `sync.history` and `requests.card_text` write nothing but also wait for a run to finish. Set 1 if your PMS objects to the concurrency. |
| <span id="key-backup-cron"></span>`backup.cron` | `""` (daily 03:00) | Automatic database backup, written to `/config/backups`. |
| <span id="key-backup-max-keep"></span>`backup.max_keep` | `10` | How many database backups to keep on disk (1-100), including manual and pre-upgrade ones. Older ones are deleted, except that the copy made before the latest upgrade is kept for 7 days. |
| <span id="key-plex-orphan-confirm-delay-s"></span>`plex.orphan_confirm_delay_s` | `30` | Seconds between the two independent reads that must both find a Shortlist collection unlabelled before Shortlist may delete it as an orphan (0-300). A single empty read never deletes anything. |
| <span id="key-sync-watch-full-days"></span>`sync.watch_full_days` | `7` | How often the reconcile pass runs, in days (1-90). Reconcile drops the cached watches of removed libraries. It keeps watches of titles no longer in any library the person can see or present only as an Agregarr trailer (see [Agregarr](../integrations.md#everything-else)), and watch history copied with **copy watch history**. It asks the server twice before dropping more than half a library. See [Schedules](../guides/schedules.md). |
| <span id="key-paused-all"></span>`paused_all` | `false` | The **Pause all people** switch under System → Run speed. While on, nobody is processed on any run, so no row is rebuilt and nobody's picks change. Nobody is disabled, and rows already on Plex stay. |

### Per-row request overrides

Any per-person row may override these in the row editor. Each field below is a row field (`PATCH
/api/collections/{id}`). NULL always means "inherit the global `requests.*` setting". See
[Different settings per row](../guides/requests.md#different-settings-per-row).

| Row field | Overrides |
| --- | --- |
| `req_min_rating` | `requests.min_rating` |
| `req_min_votes` | `requests.min_votes` |
| `req_min_demand` | `requests.min_demand`, counted within the row |
| `req_min_year` / `req_max_year` | `requests.min_year` / `requests.max_year` |
| `req_auto_send` | `requests.auto_send` |
| `req_auto_min_demand` | `requests.auto_min_demand` |
| `req_auto_min_rating` | `requests.auto_min_rating` |
| `req_max_per_row` | This row's share of `requests.max_per_run`; it can only restrict it. Blank inherits the global. `0` means this row never auto-sends, and its picks queue for approval instead. |
| `req_radarr_root_folder` | `requests.radarr.root_folder` |
| `req_radarr_quality_profile_id` | `requests.radarr.quality_profile_id` |
| `req_sonarr_root_folder` | `requests.sonarr.root_folder` |
| `req_sonarr_quality_profile_id` | `requests.sonarr.quality_profile_id` |
| `req_sonarr_monitor` | `requests.sonarr.monitor`. Applies on both routes. |
| `req_season_count` | `requests.season_count`. Blank inherits, 1-99. The editor sets it together with `req_sonarr_monitor`. |
| `req_language_mode` | `requests.language_mode` |
| `req_preferred_languages` | `requests.preferred_languages`. JSON, so `[]` (cleared) stays distinct from NULL (inherit). |
| `req_min_rating_other` | `requests.min_rating_other`. NULL inherits the global; if that is "follow the floor", this row derives it from its own `req_min_rating`. |
| `req_skip_library_keys` | No global. JSON list of the row's library keys it does not request titles for. NULL or `[]` means all of them, and a library added to Plex later is on by default. |
| `req_auto_user_tag` | `requests.auto_user_tag` |

`requests.enabled`, `requests.rating_source`, `requests.mdblist.apikey`, `requests.max_per_run` and the
Arr URLs and API keys are server-wide and can't be overridden per row. Shared rows carry none of these.

## Per-row switches

These are set on a row, in its editor or through the [rows API](api.md).

| Field | Default | What it does |
| ----- | ------- | ------------ |
| `hide_watched` | `false` | **Hide titles each person has watched**. Only on a row Plex sorts that isn't a Watch it again or Titles to ask for row. See [Who sorts this row](../guides/rows/how-a-row-is-filled.md#who-sorts-this-row). |
| `popular_days` | `null` (all time) | **Count what people watched in**, on a shared row: `30`, `90` or `null`. The Popular on this server template starts at `30`. |
| `triggers` | `[]` (never) | Refresh the row soon after someone in its audience finishes something. A list of `{event, genres, genre_rule, libraries, any_library, in_row}`. `event` is `finished_film`, `finished_episode`, `finished_season` or `finished_show`. `genre_rule` is `only` or `except`; an empty `genres` means any. An empty `libraries` means the row's own; `any_library` counts every library. `in_row` counts only titles that were in the row. |
| `trigger_gap_minutes` | `null` | Least time between those refreshes: `null` is 10 for a row per person, 60 for a shared row and 720 for an AI row that makes a new list on a schedule. |
| `theme_mode` | `"fixed"` | `"agent"` makes an [AI row with a new list on a schedule](../guides/ai.md#ai-rows-with-a-new-list-on-a-schedule), with the settings below. |
| `agent_prompt` | `""` | **What should this row do?** 10 to 2000 characters. On a Titles to ask for row it is **Tell the AI what to look for**, up to 2000 characters or empty. |
| `titles_from` | `"rows"` | **Where its titles come from**, on a Titles to ask for row: `rows`, `ai` or `both`. See [Let AI find the titles](../guides/requests.md#let-ai-find-the-titles). |
| `agent_scope` | `"everyone"` | **Who it is for**: `everyone` or `person`. |
| `agent_tools` | `[]` | **What it can look at** besides your library: `trending`, `web`, `popular`, `similar`, `watchlist`. `watchlist` needs a list for each person. |
| `agent_history` | `50` | How many of a person's newest watched titles it reads (10 to 200). |
| `agent_ask_missing` | `false` | **Also ask for titles you don't have**. They wait on the Requests page. |
| `agent_max_searches` | `6` | Most web searches for one list (1 to 20). |
| `agent_max_steps` | `10` | **Stop after** this many replies from the AI (4 to 30). |
| `agent_max_tokens` | `150000` | **Use at most** this many tokens for one list (20000 to 500000). |

## How settings take effect

### Validation

`PUT /api/settings` checks values as well as keys. `plextv.throttle_s` must be 0-60, `row.size`
must be 5-40, `paused_all` must be a boolean, and `candidates.sources` and `curator.provider` are
checked against their known values.

### Resetting a schedule

Setting a schedule key to `null` means "use the built-in default". For any schedule key,
`PUT /api/settings {"values": {"sync.check_cron": null}}` deletes the stored value and puts the job back
on the built-in cron that `GET /api/schedule` reports as `default_cron`. For `sync.check_cron` and `themes.rotate_cron` a stored `""` means off, so only `null`
restores the default. For the others, `null` and `""` do the same thing.

### Row changes

Row changes reach Plex immediately. Deleting a row, disabling a person, and dropping a
person from a row's audience all remove the now-stale collections. Renaming a row retitles its
collections in place for every person. Each row also has a
**Remove from Plex** action, under **Remove or delete** on the row (`POST /api/collections/{id}/cleanup`,
dry-runnable).

### Libraries

A row builds a Plex collection in each library it targets (`collections.library_keys`, a
list of Plex section keys; `[]` means every library of the row's media type, which is the default). Each
library uses its own watched history and fills to `row.size`. A row's `media` follows the types of its selected
libraries. See [A row in more than one library](../guides/rows/how-a-row-is-filled.md#a-row-in-more-than-one-library).

### Placement

Placement is per row and held once per audience: `collections.placement` for the owner's own
collection and `collections.placement_friends` for everyone else's (both `both`, `home`, `library` or
`off`, default `both`). `home` shows the row on the Home screen, `library` on the library's Recommended
shelf, and `off` on neither (the collection still exists and stays reachable from the library's
Collections tab). A shared row is one public collection, so it takes both Home placements and the union
of the two `library` settings. Another person's row on the Recommended shelf is also visible to the owner.

### Position on the shelf

The Position control sets where a row sits on the shelf (`collections.hub_anchor`, per library: `{"top":
true}`, `{"row": "<row slug>", "before": bool}`, `{"anchor": "<collection>", "before": bool}` or
`{"enabled": false}`, which means Shortlist never positions the row in that library). A row with no Position
set sits at the top. `row` and `anchor` are mutually exclusive, and `row` is read first.
Two rows pointing at each
other, or a row pointing at itself, is refused on save. A relation is honoured only when Shortlist
places both rows. If the row you named has Position switched off or has nothing in that library yet, the
following row falls back to the top of the shelf, in your Rows order. A foreign `anchor` must be on one
of that library's shelves. A collection switched off in the library's Manage Recommendations screen has
no position to sit next to, so the rows pointing at it keep their current place and the events feed names
the anchor that couldn't be used. Shelf order is Plex's Managed Recommendations, which are
server-wide. See [Row placement](../guides/rows/placement.md).

### AI and candidate sources

The AI provider (`curator.provider`) is optional. With `curator.provider = none`
you still get full rows and everything that uses AI is off, except that AI web search still runs through
Exa.
[AI and cost](../guides/ai.md) lists everything that uses the provider.

### Request tags

Request tags have three layers: the global `requests.tag`, a per-person `request_tag`
(`PATCH /api/users/{id}`) and a per-row `request_tag` (per-person rows only). See
[Requests](../guides/requests.md). Slugs are sanitized to the Arr tag characters (`a-z`, `0-9`, `-`)
before they are sent, so `kids_room` becomes `kids-room`. A title the Arr already tracks is not re-tagged. The Requests page lists everyone who wanted it
(`why[]`).

### Before queuing a request

Shortlist checks Radarr and Sonarr, and drops a title they already track
(it hasn't been imported into Plex yet). A title on an Arr import-exclusion list is kept but flagged
(`excluded` on `GET /api/requests`) and never auto-sent. A title that could never land waits on the Requests page
with the reason: a movie or show whose Radarr or Sonarr isn't fully set up, and a show TMDB has no TVDB id
for (also on the Overseerr route, because Overseerr hands shows to Sonarr by TVDB id). See
[Requests](api.md#requests) for the request fields.

### When a row appears (`collections.show_days`)

A list of ISO weekdays (`1` is Monday, `7` is Sunday);
`[]` means every day. On a day it is off, the row resolves to placement `off`: the collection, its
titles and its order stay as they are, and only the promotion flags are cleared. Coming back is also only a visibility change. The `rows.visibility` job applies both at midnight
(`rows.visibility_cron`), and again immediately whenever you change a row's days. A row is shown only after every account's share filters are re-merged. A paused person's rows
are never brought back by a schedule. A row shown at midnight takes its shelf position on the next run. Days are the server's local days, so a
person in another timezone sees a row turn over at the server's midnight. Some Plex clients cache the
Home screen: a Roku re-reads it on its own, a Shield needs you to leave Home and come back.

**Seasons** (`collections.seasons`, `season_lead_days`, `season_after_days`) hide a row outside its
seasons the same way, and inside a season `show_days` narrows it further. `collections.seasons` holds
the slugs of the seasons a row follows: the built-ins `valentines`, `halloween` and `christmas`, plus
any season of your own. Your own seasons are managed through `/api/seasons`. See [Seasonal rows](../guides/rows/seasonal.md).

## API access

[Who can call what](api.md#who-can-call-what) lists what each route needs.

For scripting, generate an owner token in Settings → System → API access (or
`POST /api/system/api-token`) and send it as `Authorization: Bearer <token>`. It needs no CSRF header,
and the browser-only routes refuse it. The owner can reveal it again in the Settings card or with
`GET /api/system/api-token`. Regenerating or revoking it (`DELETE /api/system/api-token`) invalidates the old
token immediately.

```
curl -H "Authorization: Bearer <token>" https://<host>/api/runs
```
