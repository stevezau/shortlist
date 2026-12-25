---
title: "Reference: settings"
description: Every Shortlist settings key with its default, grouped by area, per-row request overrides, and what changes on Plex the moment you save one.
heading: Settings reference
updated: 2026-12-26
---

## Finding and saving settings

Settings has four tabs, each with its own address:

- **Connections** (`/settings/connections`): Plex, TMDB, AI and web search, Tautulli, Trakt, MDBList,
  Overseerr or Jellyseerr, Radarr, Sonarr, and the webhook with its alert events.
- **Defaults** (`/settings/defaults`): Title sources, Refresh and variety, Row defaults and Row placement.
- **Requests** (`/settings/requests`): request sources, limits, and the "don't request these
  automatically" hold filter.
- **System** (`/settings/system`): retention, console log detail, run concurrency, the Plex request
  timeout, **Pause all people**, the **Plex audit**, [Single sign-on](../guides/single-sign-on.md), API access,
  [AI assistants](../guides/assistant-access.md) and the Danger zone (the full uninstall).

The search box finds a setting by name and jumps to it. **Disabled people see no rows at all** is on the Privacy
page, and the search box points you there. Links such as `/settings#defaults` or
`/settings#api-access` open the tab that holds that section.

Refresh and variety shows the common controls. **More recommendation controls** holds the
additional watch-history and rating controls. Switching sections keeps unfinished edits.

Automatic saves show progress, confirmation or an error near that section. Connection forms use explicit
save and test buttons. In the Defaults tab, number fields apply their bounds when you leave the field or
press Enter. Replacing or revoking an API token asks for confirmation, because existing scripts lose
access immediately.

Container environment variables, serving from a subpath, and the files under `/config` are in
[Environment and files](environment.md).

## Settings keys (DB-backed; Settings UI or `PUT /api/settings`)

Every key has its own link: `#key-` followed by the key with dots as dashes, such as
`#key-requests-min-rating`.

### Connections

Plex, Tautulli and the services titles come from.

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-plex-url"></span><span id="key-plex-token"></span>`plex.url` / `plex.token` | none | Token is stored encrypted and redacted in the API. A URL and token that answer with a different machine id are refused (409). To switch servers, uninstall while the old server is still running, then start Shortlist with a new, empty config folder. |
| <span id="key-tautulli-url"></span><span id="key-tautulli-apikey"></span>`tautulli.url` / `tautulli.apikey` | none | Optional. |
| <span id="key-tmdb-apikey"></span>`tmdb.apikey` | none | Required. Stored encrypted and redacted in the API. |
| <span id="key-trakt-client-id"></span>`trakt.client_id` | none | Trakt API key, required for the `trakt` source. Encrypted. Trakt requires a VIP subscription to create an API key, so this source is unavailable on a free Trakt account. Everything else works without it. |
| <span id="key-plex-timeout-s"></span>`plex.timeout_s` | `45` | Seconds to wait on a single Plex Media Server call before giving up and retrying. Rebuilding a big library's collection can take 15-20s or more, so too low a value times those out and forces a retry. Range 5-300. Advanced. |
| <span id="key-plextv-throttle-s"></span>`plextv.throttle_s` | `0.0` | Minimum seconds between plex.tv writes. `0` fires as fast as plex.tv accepts. On a 429 the client backs off (to at least 1s, doubling up to 30s) and eases back on clean writes, so 0 is safe. Range 0-60. |

### AI and web search

The optional AI model and the web search behind the `llm_web` source. See [AI web search](../guides/ai.md)
for what AI does and what it costs.

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-curator-provider"></span>`curator.provider` | `none` | `anthropic`, `openai`, `openai_compatible` (any local or self-hosted OpenAI-API server), `google` or `none`. |
| <span id="key-curator-api-key"></span><span id="key-curator-model"></span>`curator.api_key` / `curator.model` | none | Your own key, with a default model per provider. Optional for `openai_compatible`: a server on your own network needs none, a hosted gateway on the same API (ollama.com, OpenRouter) does. Changing the provider or server address clears the saved key, so enter the new one with it. |
| <span id="key-curator-image-model"></span>`curator.image_model` | none | The model that draws AI posters. Empty uses the built-in one: `gpt-image-2.5-flare` for OpenAI, `gemini-nano-banana-3` for Google. Google takes Gemini image models only. Clear it if you change provider, or if the model you set is retired. |
| <span id="key-curator-openai-base-url"></span>`curator.openai_base_url` | none | The URL of your local or self-hosted server (Ollama, llama.cpp, LM Studio, vLLM, LocalAI, OpenRouter). A bare host gains `/v1` automatically. While empty, Shortlist uses `curator.ollama_url`. |
| <span id="key-curator-ollama-url"></span>`curator.ollama_url` | `http://localhost:11434` | Older name for `curator.openai_base_url`, read only while that one is empty, so an OpenAI-compatible provider with no URL set calls this address. |
| <span id="key-llm-web-search-provider"></span>`llm_web.search_provider` | `native` | Which backend the `llm_web` source searches with, one of `native` (the provider's own web-search tool, Claude, GPT or Gemini only), `exa` (the hosted Exa search API), `searxng` (your own SearXNG, with no account, key or per-search bill) or `keenable` (the hosted Keenable search API, which works without a key; see `keenable.apikey`). Any external backend works with every provider, including a local model that can't search on its own. A named backend never falls back to another. |
| <span id="key-llm-web-instructions"></span>`llm_web.instructions` | `""` | Server-wide instructions for AI web search, up to 2000 characters. Empty means Shortlist's built-in guidance. A row can use it, add to it or replace it (see [AI instructions](../guides/rows/what-goes-in.md#ai-instructions)). `{count}`, `{year}` and `{last_year}` fill in; any other brace is sent as typed. Changing it rebuilds every row that uses it on its next run. |
| <span id="key-exa-apikey"></span>`exa.apikey` | none | Exa web-search API key. Powers the `llm_web` source for any provider (`searxng.url` and `keenable.apikey` are the alternatives; you need only one backend). Encrypted. |
| <span id="key-exa-search-type"></span>`exa.search_type` | `deep-lite` | How hard Exa works on each search: `instant`, `auto`, `deep-lite` or `deep`. `instant` and `auto` cost less and return fewer titles; `instant` also puts a release year on few of them, and Shortlist needs the year to look a title up. Each search is cached for 7 days and shared across every person on the server. A search made at one depth is not reused at another, so a new depth applies from the next run. See Exa's pricing for current prices. |
| <span id="key-searxng-url"></span>`searxng.url` | none | Address of your own [SearXNG](https://docs.searxng.org) instance, for example `http://your-host:8080`. Powers the `llm_web` source for any provider. SearXNG forwards each query to real search engines (Google, Brave, DuckDuckGo and others), so queries leave your network. Those engines rate-limit and CAPTCHA self-hosted instances, so some fail on any given search; the **Test** button names them. Its JSON API must be enabled: add `json` to `search.formats` in SearXNG's `settings.yml` and restart, or it answers with a 403. A reverse-proxy subpath (`https://example.com/searxng`) is kept as given. |
| <span id="key-searxng-username"></span>`searxng.username` | none | Only if you keep SearXNG behind a reverse-proxy login. |
| <span id="key-searxng-password"></span>`searxng.password` | none | Password for that login. Encrypted. Put the login here, not in `searxng.url`: a URL carrying `user:pass@` is rejected, because the URL is stored in the clear, returned by the API and recorded in the audit log. |
| <span id="key-keenable-apikey"></span>`keenable.apikey` | none | Optional [Keenable](https://docs.keenable.ai) API key for the `llm_web` source when `llm_web.search_provider` is `keenable`. Encrypted, never returned. With no key, Shortlist searches Keenable's keyless endpoint, which is rate limited per IP (1,000 searches an hour); a key moves the same search to the keyed endpoint for higher limits. Keenable logs each query and the IP address, with or without a key, and only an Enterprise zero-data-retention agreement changes that ([Keenable's data and privacy page](https://docs.keenable.ai/data-privacy)). Queries are built from watch history, so this discloses personal data, as `searxng.url` does. Shortlist sends only the query (no usernames), `max_results`, an 800-character `snippet_max_length` and `moderation: moderate`; the keyless request also carries `X-Keenable-Title: Shortlist`. |

For Ollama, set `OLLAMA_CONTEXT_LENGTH=16384` or higher. See
[Ollama: raise the context window](../guides/ai.md#ollama-raise-the-context-window).

Web search cost follows the number of distinct recent watches across your people,
because a title many people watched is searched once for everyone. With Exa, SearXNG or Keenable set up, the
AI web search card in Settings shows "Last run: N web searches".

### Rows and recommendations

The default row, shelf order, and how titles are found and ranked.

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-row-name-template"></span>`row.name_template` | `✨ {library_name} Picked for You` | `{library_name}` (the delivering library), `{top_seed}` and `{user}` placeholders. This is the default row's title, so editing it renames every person's collection on Plex immediately. Refused with a 422 if another row that can build in the same library would get the same title. Rows that can never meet in a library may share a title. The same check applies when you create or rename a row, or change its libraries, media type or build. |
| <span id="key-row-size"></span>`row.size` | `15` | Any whole number 5-40. Size per library: each library a row targets fills to this. |
| <span id="key-rows-manage-shelf-order"></span>`rows.manage_shelf_order` | `true` | Whether Shortlist sets the Recommended shelf order. `true` applies each row's own placement at the end of every run. `false` never reorders the shelf and leaves the order to a co-managing tool such as Agregarr or Kometa. With it off, new rows start at the bottom of the shelf, because Plex appends a new collection to the end. |
| <span id="key-recommendations-watched-pct"></span>`recommendations.watched_pct` | `0.0` | Maximum share of a row that may be already-finished titles (0 = all fresh, 1 = no filtering). Per-row overridable. The already-finished set is each person's complete watched set, including titles they only marked watched. See [Watched titles](concepts.md#watched-titles-and-why-one-can-still-be-recommended). |
| <span id="key-recommendations-refresh-days"></span>`recommendations.refresh_days` | `8` | Refresh cadence in days, from 0 to 365: 0 = frozen once built, 1 = rebuild every night, N = every N days. On a rebuild night the strongest two thirds stay and the weakest third is swapped for new picks. On other nights the row is reused unchanged, with no Plex write. Per-row overridable. A row whose name uses `{top_seed}`, or that cycles its seed, always rebuilds nightly, and the editor hides the control for it. |
| <span id="key-recommendations-idle-hold-days"></span>`recommendations.idle_hold_days` | `0` | Days a row waits when its owner has watched nothing since it was built. `0` is off. Set to N and a row due to rebuild is left alone, with no re-pick and no Plex write, until they watch something or the row is N days old. It must be higher than the row's effective `recommendations.refresh_days` to do anything. A `{top_seed}` row rebuilds nightly, so any hold above 1 day works there. The Settings control, the row editor and `/api/support/row-schedule` warn when a hold cannot fire. Per-row overridable. A settings change (including a blocked seed) ends the hold early, and so does a moved seed on a `{top_seed}` row. It does not apply to a row that cycles its seed (`seed_window > 1`) or to a shared row. It saves Plex writes, not AI tokens. The run trace reports it per row and library as `held_idle`. See [Picks](../guides/picks.md). |
| <span id="key-recommendations-recency"></span>`recommendations.recency` | `0.5` | How much a title's release date counts when ranking, from -1 to 1. 0 ignores age. 1 halves a title's weight for every 8 years of age (0.5 is every 16). A negative value leans older: older titles gain a bounded boost of `1 + 0.5 × strength × (1 − e^(−age/40 years))`, never more than +50%. It only reorders titles; to exclude by age, use a row's `min_year` and `max_year`. A show's age is its first-air year. Per-row overridable. Set `0` for age-blind ranking. |
| <span id="key-recommendations-genre-avoidance"></span>`recommendations.genre_avoidance` | `0.0` | How much ranking lowers titles in genres a person watches less often than your libraries offer them, from 0 (off) to 1. |
| <span id="key-recommendations-franchise"></span>`recommendations.franchise` | `0.0` | How strongly ranking lifts a film in the same TMDB collection as one the person watched, from 0 (off) to 1. |
| <span id="key-recommendations-cast"></span>`recommendations.cast` | `0.0` | How strongly shared cast members lift a title in the ranking, from 0 (off) to 1. |
| <span id="key-recommendations-recent-count"></span>`recommendations.recent_count` | `10` | How many of a person's most recent watches the `llm_web` source searches per row (1-25) with Exa, SearXNG or Keenable. With the AI provider's own search it has no effect: which rows use AI web search, the model and the schedule set its cost. One cached search each, "what to watch if you liked X". Results are cached 7 days and shared across people. Overridable per row, and per person on a row (User → Rows); each falls back to the next: person, then row, then this global. |
| <span id="key-recommendations-favourite-count"></span>`recommendations.favourite_count` | `0` | How many long-time favourites (0-10) the AI web search also draws on: films watched twice or more, shows finished or with 20+ episodes watched, and anything rated 4 stars or more, strongest first. Counted from any time and fixed week to week. `0` adds none. Overridable per row and per person on a row, like `recent_count`. Settings shows presets: Recent only (0/0), A little older (3/3), Balanced (6/6), Deep (10/10), or Custom. Cost: nothing extra with the AI's own search; one more cached search each with Exa (and the AI is asked to give each group its fair share of picks); one more search each on your server with SearXNG. |
| <span id="key-recommendations-older-count"></span>`recommendations.older_count` | `0` | How many older watches (0-10) the AI web search also draws on: titles from before the recent ones that are not favourites, not rated low, not blocked, and not shows they dropped early. One is taken from each part of their history, and a new set rotates in each week. `0` adds none. Overridable per row and per person on a row. Costs the same as `favourite_count`. |
| <span id="key-recommendations-older-lookback-years"></span>`recommendations.older_lookback_years` | `0` | How far back older watches may reach: `0` for any time, or `5`, `3` or `1` years. Server-wide only. Favourites always count from any time. |
| <span id="key-recommendations-max-seeds"></span>`recommendations.max_seeds` | `30` | How many of a person's watched titles every discovery source (not only `llm_web`) searches from. Fewer gives a tighter row about a couple of things; more gives broader coverage of their taste. Minimum 5 globally (5-100); rows can go down to 1 (1-100), which a `{top_seed}` row wants. |
| <span id="key-recommendations-min-history"></span>`recommendations.min_history` | `10` | How many titles someone must have watched before Shortlist recommends from their taste (1-100). Below it they are a cold start and get what `recommendations.cold_start` says. |
| <span id="key-recommendations-cold-start"></span>`recommendations.cold_start` | `popular` | What a cold-start person gets. `popular` is a row of the server's highest-rated titles. `skip` builds no row for them and removes any row they already have. Overridable per row. A `{top_seed}` row is not built for a cold-start person either way unless it has a `fallback_name`, because it still needs a title. |
| <span id="key-recommendations-rating-source"></span>`recommendations.rating_source` | `tmdb` | Whose score a row ordered by **Highest rated** sorts on. `tmdb` is already on every candidate and costs no lookups. `imdb`, `trakt`, `tomatoes` and `metacritic` come from MDBList (one cached lookup per title, shared by every row and person) and need `requests.mdblist.apikey`. Without a key, once the daily quota is spent, or when MDBList can't be reached, the row falls back to TMDB for its whole ordering. A row Plex sorts uses Plex's own audience rating instead (see [Who sorts this row](../guides/rows/what-goes-in.md#who-sorts-this-row)). |
| <span id="key-candidates-sources"></span>`candidates.sources` | `["tmdb_similar","tmdb_discover"]` | Sources to pool: `tmdb_similar`, `tmdb_discover`, `trakt`, `llm_web`. Each enabled source gets a fair share of the pooled candidates. A row can override this with `collections.candidate_sources` (`[]` inherits). |
| <span id="key-recommendations-blocked-shared-seeds"></span>`recommendations.blocked_shared_seeds` | `[]` | TMDB ids kept out of every shared row. A bare id blocks the movie and the show with that number; `{"tmdb_id": 1399, "media_type": "show"}` blocks only that one. Separate from each person's own blocked seeds. |
| <span id="key-recommendations-use-plex-ratings"></span>`recommendations.use_plex_ratings` | `true` | When on, a title someone rated low in Plex stops being used to find similar things for them. The rating arrives on the watched read Shortlist already makes, so it costs no extra calls, and one person's rating never reaches another's row. Never applied to a shared row. Ratings that look tool-written (Kometa and similar tools sync IMDb scores into the same field) are ignored: Plex's own controls write whole numbers only, and if an account's ratings are mostly fractional, all of them are ignored. |
| <span id="key-recommendations-dislike-threshold"></span>`recommendations.dislike_threshold` | `2.0` | The 0-10 Plex rating at or below which a title counts as disliked, inclusive. 2 is one star, which is also where a thumbs-down lands. Range 0-6. |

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
| <span id="key-requests-target"></span>`requests.target` | `arr` | Where a request is filed. `arr` posts to Radarr and Sonarr directly. `overseerr` files a request in Overseerr, Jellyseerr or Seerr and lets it drive them (its blocklist is honoured where the build serves one). On the `overseerr` route the Radarr and Sonarr targets and every per-row quality-profile and root-folder override are ignored, because Overseerr owns those choices. How much of a show to grab still applies (see `requests.sonarr.monitor`). |
| <span id="key-requests-overseerr-url"></span><span id="key-requests-overseerr-apikey"></span>`requests.overseerr.url` / `.apikey` | none | Overseerr, Jellyseerr or Seerr (all share the `/api/v1` API). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-overseerr-request-as-user-id"></span>`requests.overseerr.request_as_user_id` | `0` | Which Overseerr account requests are filed as. The picker lists every account, local ones first and people after, with whether each auto-approves. Choosing a person puts their name on every request and spends their quota. `0` files as the API key's own account, normally an admin, so requests auto-approve and go straight to Radarr and Sonarr. Point it at an account without auto-approve to add an approval step inside Overseerr, where that account's own approval, request permission and quota apply (sent as `X-API-User`). Shortlist never creates the account. |
| <span id="key-requests-radarr-url"></span><span id="key-requests-radarr-apikey"></span>`requests.radarr.url` / `.apikey` | none | Radarr (movies). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-radarr-quality-profile-id"></span><span id="key-requests-radarr-root-folder"></span>`requests.radarr.quality_profile_id` / `.root_folder` | `0` / none | Picked from dropdowns in the UI, fetched from Radarr. |
| <span id="key-requests-sonarr-url"></span><span id="key-requests-sonarr-apikey"></span>`requests.sonarr.url` / `.apikey` | none | Sonarr (shows). Key stored encrypted and redacted. The address may carry a `user:password@` login, which is stored as typed. It may not have a `?` or `#` part. |
| <span id="key-requests-sonarr-quality-profile-id"></span><span id="key-requests-sonarr-root-folder"></span>`requests.sonarr.quality_profile_id` / `.root_folder` | `0` / none | Picked from dropdowns in the UI, fetched from Sonarr. |
| <span id="key-requests-sonarr-monitor"></span>`requests.sonarr.monitor` | `all` | How much of a show a request takes, on both routes: `all`, `firstSeason`, `lastSeason`, `pilot` or `none`. `all` takes the whole back catalogue. `firstSeason` and `lastSeason` take `requests.season_count` seasons from the start or the end. `pilot` and `none` (add unmonitored) are Sonarr-only: via Overseerr a show set to one is not sent and lands in the inbox as an error. Every mode except `all` is sent with `monitorNewItems: none`, so a restricted show does not pick up new seasons as they air. Shows Sonarr already tracks are skipped whole, so this applies only to a new add. |
| <span id="key-requests-season-count"></span>`requests.season_count` | `1` | How many seasons `firstSeason` and `lastSeason` take, 1-99. Ignored by every other mode. Via Overseerr the season numbers come from TMDB (specials and empty seasons excluded; `lastSeason` skips the newest seasons if they have not started airing) and are sent as a list. Via Sonarr they are marked on the series itself, and `lastSeason` also skips them by TMDB's air dates when TMDB and Sonarr list the same seasons. |
| <span id="key-requests-rating-source"></span>`requests.rating_source` | `tmdb` | `tmdb` (no setup), `imdb`, `trakt`, `tomatoes` (Rotten Tomatoes) or `metacritic`. Every non-TMDB source comes from MDBList, normalised to a 0-10 scale. |
| <span id="key-requests-mdblist-apikey"></span>`requests.mdblist.apikey` | none | Free MDBList key, required for any non-TMDB rating source. Encrypted. One lookup returns every source and is cached 7 days. On a 429 (daily cap) the rating gate falls back to TMDB and the owner is notified. When MDBList can't be reached, titles it hasn't already rated are not requested, nothing is rated from TMDB instead, and the owner is notified. |
| <span id="key-requests-min-rating"></span>`requests.min_rating` | `7.0` | Score floor (0-10) on the chosen source. |
| <span id="key-requests-language-mode"></span>`requests.language_mode` | `any` | How a title's original language is treated. `any` is one bar for everything. `prefer`: other languages must clear `requests.min_rating_other` to auto-send, and below it they wait in the inbox. `only`: other languages are never requested, and those titles are dropped. |
| <span id="key-requests-preferred-languages"></span>`requests.preferred_languages` | `["en"]` | ISO 639-1 codes counted as preferred (TMDB's `original_language`). Not read while the mode is `any`. An empty list in `only` mode requests nothing. A title whose language is unknown (only a non-TMDB source such as Trakt produces one) counts as preferred. |
| <span id="key-requests-min-rating-other"></span>`requests.min_rating_other` | unset | Auto-send floor for a title not in a preferred language, when the mode is `prefer`. Unset (`null`) follows `requests.min_rating` + 1.5, so a 6.0 server starts at 7.5 and an 8.0 server at 9.5. Set a number to pin it. `0` lets every title through. |
| <span id="key-requests-min-votes"></span>`requests.min_votes` | `100` | Vote-count floor on the chosen source. |
| <span id="key-requests-min-demand"></span>`requests.min_demand` | `1` | Request only titles wanted by at least N distinct people within one row. Counted per row, so a title one person wants in three rows counts 1 in each. |
| <span id="key-requests-min-year"></span>`requests.min_year` | `0` | `0` is no lower bound; otherwise request only titles from this year or later (a show is judged by its first-air year). |
| <span id="key-requests-max-year"></span>`requests.max_year` | `0` | `0` is no upper bound; otherwise request only titles from this year or earlier. With `min_year` this forms a release-year window. A candidate with no known year is excluded whenever either bound is set. |
| <span id="key-requests-max-per-run"></span>`requests.max_per_run` | `5` | Hard cap on titles auto-requested per run, both apps. When `requests.rating_source` is not `tmdb`, it also sets the run's [MDBList lookup budget](../guides/requests.md#nothing-is-being-requested-at-all), so raising it lets a run rate more titles. |
| <span id="key-requests-auto-send"></span>`requests.auto_send` | `true` | `false` queues every qualifying title for manual sending. |
| <span id="key-requests-hold-genres"></span>`requests.hold_genres` | `[]` | TMDB movie genre ids never requested automatically. A movie in any of them waits in the inbox, and sending it from there still works. |
| <span id="key-requests-hold-tags"></span>`requests.hold_tags` | `{}` | TMDB tag ids mapped to their names, for example `{"156205": "concert film"}`. A movie carrying any of them waits in the inbox. |
| <span id="key-requests-hold-except-companies"></span>`requests.hold_except_companies` | `{}` | TMDB company ids mapped to their names, for example `{"41077": "A24"}`. A movie the hold genres or tags match is still sent automatically when one of these is among its production companies. |
| <span id="key-requests-hold-except-min-rating"></span>`requests.hold_except_min_rating` | `null` | A movie the hold genres or tags match is still sent automatically when rated at least this on `requests.rating_source`. `null` is off. |
| <span id="key-requests-hold-show-genres"></span>`requests.hold_show_genres` | `[]` | TMDB TV genre ids (for example `10764`, Reality) never requested automatically. A show in any of them waits in the inbox. |
| <span id="key-requests-hold-show-tags"></span>`requests.hold_show_tags` | `{}` | TMDB tag ids mapped to their names, for example `{"210024": "anime"}`. A show carrying any of them waits in the inbox. |
| <span id="key-requests-hold-show-except-companies"></span>`requests.hold_show_except_companies` | `{}` | Like `requests.hold_except_companies`, for shows. Matches a show's production companies. |
| <span id="key-requests-hold-show-except-min-rating"></span>`requests.hold_show_except_min_rating` | `null` | Like `requests.hold_except_min_rating`, for shows. |
| <span id="key-requests-auto-min-demand"></span>`requests.auto_min_demand` | `3` | Auto-send only titles wanted by at least N distinct people within one row (see `requests.min_demand`). |
| <span id="key-requests-auto-min-rating"></span>`requests.auto_min_rating` | `8.0` | ...and rated at least this on the chosen source. The rest are queued. |
| <span id="key-requests-tag"></span>`requests.tag` | `shortlist` | Global tag on every requested title, created in the app. `""` means no tag. Arr route only: Overseerr's request carries no tags, so neither this nor `requests.auto_user_tag` travels that route, and the `request_as_user_id` account is the attribution instead. |
| <span id="key-requests-auto-user-tag"></span>`requests.auto_user_tag` | `false` | Also tag each requested title with the wanting person's slug, so the Arr shows who it was added for. A person's own `request_tag` replaces the slug, and a row may override this either way (`req_auto_user_tag`). See [Requests](../guides/requests.md). |

### Notifications

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-notify-webhook-enabled"></span>`notify.webhook.enabled` | `false` | Send alerts to a webhook. |
| <span id="key-notify-webhook-url"></span>`notify.webhook.url` | none | The webhook address. Secret: encrypted at rest, shown as dots. |
| <span id="key-notify-webhook-events"></span>`notify.webhook.events` | `["run.partial", "run.failed", "privacy.exposure"]` | Which events are sent: `run.started`, `run.finished`, `run.partial`, `run.failed`, `run.stopped`, `job.started`, `job.finished`, `job.failed`, `job.skipped`, `privacy.exposure`, `requests.waiting`, `update.available`. See [Outgoing notifications](api.md#outgoing-notifications). |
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
| <span id="key-themes-rotate-cron"></span>`themes.rotate_cron` | `""` (daily 01:30) | **Pick new row themes**: for every AI row set to Explore, moves each person to their next theme when the current one has run its course, and writes the following theme a day early. Asks your AI provider only when a theme is needed. Changes nothing on Plex; a row picks up its new theme the next time it builds. Like `sync.check_cron`, it can be switched off (Jobs → Pick new row themes → **Off**), and **Built-in** deletes the stored value. |

### System

| Key | Default | Notes |
| --- | --- | --- |
| <span id="key-log-level"></span>`log.level` | `DEBUG` | Container log verbosity: `ERROR`, `WARNING`, `INFO`, `DEBUG` or `TRACE`. DEBUG narrates a run in full: per-source candidate counts, AI calls with timing and tokens, cache hits and throttle waits. TRACE adds full AI prompts. INFO trims to stage narration. Applied live. TRACE reaches the container log only; the in-app Logs view has no TRACE filter. |
| <span id="key-run-concurrency"></span>`run.concurrency` | `4` | How many people a run processes at once (1-16). Only history, candidate and AI reads overlap; every Plex and plex.tv write stays serial. 1 runs people one at a time. |
| <span id="key-runs-retention"></span>`runs.retention` | `3` | Months of run history to keep. After each run, anything older is deleted (runs, per-person traces, activity logs and finished background jobs; the newest job of each kind is kept). Picks and current delivery records are kept, so watched-pick counts, watch tracking and Plex row cleanup continue. Play history (every account's plays) is kept for this long or six months, whichever is longer. `0` keeps run history for ever, and play history for six months. |
| <span id="key-events-retention"></span>`events.retention` | `0` (forever) | Months of the audit trail (`events`) to keep (0-24). `0` never prunes. Set from Settings → System → "Change log kept". |
| <span id="key-jobs-max-parallel-readonly"></span>`jobs.max_parallel_readonly` | `3` | How many background jobs that write nothing to Plex or plex.tv may run at once (1-8), for example a backup or a webhook alert. Jobs that do write are always exclusive and never overlap a run; `sync.users` is one, because it renames collections. `sync.history` writes nothing but also waits for a run to finish. Set 1 if your PMS objects to the concurrency. |
| <span id="key-backup-cron"></span>`backup.cron` | `""` (daily 03:00) | Automatic database backup, written to `/config/backups`. |
| <span id="key-backup-max-keep"></span>`backup.max_keep` | `10` | How many database backups to keep on disk (1-100), including manual and pre-upgrade ones. Older ones are deleted. |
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
Arr URLs and API keys are server-wide and can't be overridden per row. Shared rows carry none of these,
because they are built from already-watched titles and surface nothing missing.

## How settings take effect

When a change applies, and what happens on Plex without waiting for a run.

### Validation

`PUT /api/settings` checks values as well as keys. `plextv.throttle_s` must be 0-60, `row.size`
must be 5-40, `paused_all` must be a boolean, and `candidates.sources` and `curator.provider` are
checked against their known values.

### Resetting a schedule

Setting a schedule key to `null` means "use the built-in default". For any of the eight schedule keys,
`PUT /api/settings {"values": {"sync.check_cron": null}}` deletes the stored value and puts the job back
on the built-in cron that `GET /api/schedule` reports as `default_cron`. The live trigger is rebuilt in
the same request. For `sync.check_cron` and `themes.rotate_cron` a stored `""` means off, so only `null`
restores the default. For the other six, `null` and `""` do the same thing.

### Row changes

Row changes reach Plex immediately. Deleting a row, disabling a person, and dropping a
person from a row's audience all remove the now-stale collections. Renaming a row retitles its
collections in place for every person. A reconcile only touches the collection last delivered for that
person's row, so it never touches another person's row or another tool's collection. Each row also has a
**Remove from Plex** action, under **Remove or delete** on the row (`POST /api/collections/{id}/cleanup`,
dry-runnable), for an on-demand sweep. Every reconcile is audited.

### Libraries

A row builds a Plex collection in each library it targets (`collections.library_keys`, a
list of Plex section keys; `[]` means every library of the row's media type, which is the default). Each
targeted library seeds from its own watched history and fills to `row.size` on its own, so a movies-and-TV
watcher gets a full movie row and a full TV row. A row's `media` follows the types of its selected
libraries. See [A row in more than one library](../guides/rows/what-goes-in.md#a-row-in-more-than-one-library).

### Placement

Placement is per row and held once per audience: `collections.placement` for the owner's own
collection and `collections.placement_friends` for everyone else's (both `both`, `home`, `library` or
`off`, default `both`). `home` shows the row on the Home screen, `library` on the library's Recommended
shelf, and `off` on neither (the collection still exists and stays reachable from the library's
Collections tab). A shared row is one public collection, so it takes both Home placements and the union
of the two `library` settings. Another person's row on the Recommended shelf is also visible to the owner,
because the owner has no share filter to exclude it with. Shortlist says so at the control.

### Position on the shelf

The Position control sets where a row sits on the shelf (`collections.hub_anchor`, per library: `{"top":
true}`, `{"row": "<row slug>", "before": bool}`, `{"anchor": "<collection>", "before": bool}` or
`{"enabled": false}`, which means Shortlist never positions the row in that library). A row with no Position
set sits at the top. `row` and `anchor` are mutually exclusive, and `row` is read first.
A row is named by slug because a per-person row is one collection per person. Two rows pointing at each
other, or a row pointing at itself, is refused on save. A relation is honoured only when Shortlist
places both rows. If the row you named has Position switched off or has nothing in that library yet, the
following row falls back to the top of the shelf, in your Rows order. A foreign `anchor` must be on one
of that library's shelves. A collection switched off in the library's Manage Recommendations screen has
no position to sit next to, so the rows pointing at it keep their current place and the events feed names
the anchor that couldn't be used. `pin_top` is a legacy field that `POST` and `PATCH
/api/collections` still accept and return. It has no effect on Plex. The Rows page shows **Pinned to top** for
it, and saving the row in the editor turns it into a Top position for each of its libraries that has none. Shelf order is Plex's Managed Recommendations, which are
server-wide. See [Row placement](../guides/rows/placement.md).

### AI and candidate sources

The AI provider (`curator.provider`) is optional, and ranking uses no AI. It powers AI web search (the
`llm_web` source, the one candidate source that uses it), AI-written rows and AI poster images. With
`curator.provider = none` you still get full rows, and all three are off, except that AI web search still
runs through Exa.
When a source's dependency is missing, the Settings UI keeps the toggle usable and shows an inline fix.
[AI and cost](../guides/ai.md) lists everything that uses the provider.

### Request tags

Request tags have three layers: the global `requests.tag`, a per-person `request_tag`
(`PATCH /api/users/{id}`) and a per-row `request_tag` (per-person rows only). See
[Requests](../guides/requests.md). Slugs are sanitized to the Arr tag characters (`a-z`, `0-9`, `-`)
before they are sent, so `kids_room` becomes `kids-room`. The tag records who triggered the original add.
A title the Arr already tracks is skipped whole, tags included. The full list of people who wanted it is
in the Requests inbox (`why[]`).

### Before queuing a request

Shortlist checks Radarr and Sonarr, and drops a title they already track
(it hasn't been imported into Plex yet). A title on an Arr import-exclusion list is kept but flagged
(`excluded` on `GET /api/requests`) and never auto-sent. A title that could never land waits in the inbox
with the reason: a movie or show whose Radarr or Sonarr isn't fully set up, and a show TMDB has no TVDB id
for (also on the Overseerr route, because Overseerr hands shows to Sonarr by TVDB id). See
[Requests](api.md#requests) for the request fields.

### When a row appears (`collections.show_days`)

A list of ISO weekdays (`1` is Monday, `7` is Sunday);
`[]` means every day. On a day it is off, the row resolves to placement `off`: the collection, its
titles and its order stay as they are, and only the promotion flags are cleared. Coming back is also only a visibility change. The `rows.visibility` job applies both at midnight
(`rows.visibility_cron`), and again immediately whenever you change a row's days. Showing a row re-merges
every account's share filters first and doesn't promote anything if that fails. A paused person's rows
are never brought back by a schedule. The job doesn't reorder the shelf, so a row shown at midnight sits
in its library's default slot until the nightly run places it. Days are the server's local days, so a
person in another timezone sees a row turn over at the server's midnight. Some Plex clients cache the
Home screen: a Roku re-reads it on its own, a Shield needs you to leave Home and come back.

**Seasons** (`collections.seasons`, `season_lead_days`, `season_after_days`) hide a row outside its
seasons the same way, and inside a season `show_days` narrows it further. `collections.seasons` holds
the slugs of the seasons a row follows: the built-ins `valentines`, `halloween` and `christmas`, plus
any season of your own. Your own seasons are managed through `/api/seasons` and are not settings. Their
slug is unique and never changes. See [Seasonal rows](../guides/rows/seasonal.md).

## API access

[Who can call what](api.md#who-can-call-what) lists what each route needs. Changes made with the owner
session need the `x-shortlist-csrf: 1` header.

For scripting, generate an owner token in Settings → System → API access (or
`POST /api/system/api-token`) and send it as `Authorization: Bearer <token>`. It needs no CSRF header,
and the browser-only routes refuse it. The token is stored encrypted and
stays revealable to the owner in the Settings card and `GET /api/system/api-token`. It never appears in
`GET /api/settings`. Regenerating or revoking it (`DELETE /api/system/api-token`) invalidates the old
token immediately.

```
curl -H "Authorization: Bearer <token>" https://<host>/api/runs
```
