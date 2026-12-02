# Cut from docs/reference (design history, internals, measurements)

Moved out of the user docs under the owner decision on user-facing writing. One entry per item, with its
source page. Setting keys, endpoint paths and env var names stayed in the docs.

## concepts.md

- **Show cap at 0% (1.2).** A 0% row used to exclude only finished shows, so a show someone was two episodes
  into could be recommended straight back. A live probe of a real server found `?type=2&unwatched=0`
  returning shows as little as 1.1% watched (2 of 176), and five of ten started shows were still eligible.
  From 1.2, at 0% "started" means watched. Rows above 0% were unchanged.
- **Watched read measurement.** On one real server `viewCount > 0` found about 13k watched titles where the
  playback-history API returned about 1k.
- **Plex endpoints used for the watched read.** The per-share `accessToken` comes from
  `GET /api/servers/{machine}/shared_servers`; the set is read from `library/sections/{key}/all?unwatched=0`
  with `viewCount` (movies) and `viewedLeafCount`/`leafCount` (shows). Rewatch rows use the per-row
  `rewatch` flag; `unstarted_only` matters only when the cap is above 0.
- **Watched vs finished data point.** On a real 47-user server, of 158 show picks credited as watched only
  21 had been finished and 31 were a single episode. A lone Watched count flatters television structurally.
  Also quoted in guides/interface.md and api.md.
- **Backfill of `picks.finished_at` (migration 0072).** Films were backfilled exactly, since a film's
  watched flag is completion. Series were left empty and fill in going forward: which shows are past the bar
  is knowable, but when they crossed it is not, and inventing a date would file old watches in the wrong
  week of the trend chart.
- **Watching-account copy internals.** `placement_friends` is what the "take rows off the library shelf"
  button flips on every per-person row. On a real account 342 of 535 watched shows were part-watched, which
  is why the copy writes per episode (marking a show marks every episode).
- **Copy dates.** Every write (`/:/scrobble`, `/:/progress`, `/:/timeline`) is stamped now and no endpoint
  accepts a date. The true date is kept in `watched_titles.source_viewed_at` (never overwritten by the
  watch sync, never deleted with its row; NULL means `viewed_at` is true). The play log is copied onto the
  target's `watch_events` with original timestamps, tagged `source='transfer'` and excluded from pick
  attribution. A scrobble writes no entry to Plex's own history log. Writes go oldest first because
  `lastViewedAt` order drives Continue Watching.
- **Ranking identifiers.** Plain-word replacements for `MIN_FILLER_AFFINITY` (0.35) and `pre_rank`'s
  per-source round-robin. The run log reports a short row at INFO.
- **Upgrade note on `|`.** Plex reads conditions joined with `|` as or. Versions before the fix joined
  restrictions that way, which switched the owner's restriction off. The first privacy pass after upgrading
  repaired it and reported the accounts it fixed (issue #116).
- **Labels for co-managing tools.** A 46-account server has 46 per-person labels plus one per shared row, and
  the list goes stale when someone joins or leaves, which is why the constant `shortlist` label exists.
- **Rows already on the server.** Rows that already existed were excluded by an earlier run. If plex.tv fails,
  Shortlist stops the early merge for that run and the end-of-run privacy step hides the row (plex-safety
  rule 1).
- **Privacy Check removal.** Earlier versions ran an automatic Privacy Check that verified hiding before each
  write and refused to write if it couldn't confirm it. It was removed at the maintainer's request
  (2026-07-16). Hiding still happens on every run but is no longer verified after the fact.
- **Float shelf position.** Measured on a real server: one top-rebuild collapsed 72 of 94 hubs onto the single
  value 1000. Shortlist spreads positions 1000 apart. Source: guides/rows/placement.md "Why every move goes to
  the bottom".

## settings.md

- **`rows.hub_anchor` setting removed.** Placement is per row. It was a second place to set the same thing
  and disagreed with its own screen: "Wherever Plex puts them" wrote no entry, and no entry anywhere meant
  top of the shelf, while the moment one library was configured, every other one silently meant leave alone.
- **`llm_web.search_provider` `auto` removed in 1.3.** It unioned native with an external backend. Migration
  0063 pinned every existing install to the backend it was actually using.
- **Pre-merge names.** `ollama` was the pre-merge `curator.provider` name, still accepted;
  `curator.ollama_url` was the pre-merge key for `curator.openai_base_url`, still read as a fallback.
- **`tmdb.apikey`.** An install that predates encryption had its plaintext value encrypted on the next boot.
- **Exa search types.** Measured live on one query with Shortlist's structured output: `deep-lite` extracted
  42 titles, `deep` 32, `instant` 11; `auto` measured weakest; `fast` extracted zero and `deep-reasoning`
  matched `deep` for twice the wait and more money, so neither is offered (a stored dropped value falls back
  to the default). `instant` puts a year on barely one title in nine. Prices at the time: `instant` and
  `auto` $0.007, `deep-lite` and `deep` $0.012. All six values remain valid on Exa's API.
- **Web search cost measurement.** Run 18 on a 46-user server (3 Sep 2026): 662 billable Exa searches and
  380 cache hits (36% hit rate) for $7.94 a night at `deep-lite`.
- **`recommendations.refresh_days`.** Was `recommendations.freshness`, a 0-1 fraction stretched onto 1-14
  days. Migration 0065 converted every stored value, so no row changed pace.
- **`idle_hold_days` rationale.** The ceiling is what makes it a hold rather than a freeze: the row nobody
  watches most needs to look different next time they open Plex. A hold on a frozen row (cadence 0) never
  fires. Overridden in progress by a settings change (including a blocked seed) and by a moved seed on a
  `{top_seed}` row. The candidate gather runs above the rebuild decision, so it saves Plex writes, not AI
  tokens.
- **`recommendations.recency`.** 0 reproduces how ranking worked before the setting existed. Upgrading to the
  release that introduced it shifted every row towards newer titles on its next rebuild night. Older side:
  at -1 a 10-year-old title scores +11%, a 25-year-old +23%, a 40-year-old +32%.
- **`max_seeds` floor.** Seeds are shared across the media types a row covers, so a global 1 or 2 would leave
  every movies-and-TV row with one half unseeded.
- **`blocked_shared_seeds` and `use_plex_ratings` rationale.** A shared row is public, so one person's block
  would become a server-wide edit nobody else can see or undo. On a real 50-account server an unrated title
  was 99.7% of watches. Fractional ratings are treated as tool-written because Plex's controls write whole
  numbers only.
- **`privacy.sync_cron`.** The cheapest safety net against drift now that nothing verifies hiding after the
  fact.
- **`rows.visibility_cron`.** Midnight, not 03:30 with the runs, because a Monday row would otherwise stay on
  Home until 03:30 Tuesday. Costs one visibility write of about 5ms per collection; rebuilding membership can
  take up to about 26s per operation on a large TV library. The job is idempotent and holds no state. A
  seasonal row with no `show_days` takes a midnight pass for seven nights after its shown-state changes.
  The season a row builds for is resolved when the run context is built, and the night before one opens.
- **`sync.check_cron`.** Runs after the rows build (03:30) and the 05:30 privacy pass.
- **`sync.watch_full_days` (issue #108).** Every watch-history read reads each library in full. Reconcile gates
  only sweeping a library removed from the server. A change-ordered read (`lastViewedAt`) misses a series
  marked watched by hand, because a show's own date can lag its episodes. Reading everything cost 27.4s
  against 27.3s on a live 47-user, 3-library server.
- **`maintenance.prune_cron`.** Last of the night so it trims a settled database.
- **`events.retention`.** Kept forever by default because "what changed on whose share at 03:31" is the record
  you want after run detail is gone.
- **`jobs.max_parallel_readonly`.** Share-filter writes are read-modify-write merges, so two at once would
  lose one.
- **`row.name_template` 422.** Per-person rows share a label and are told apart by title within a library, so
  two rows rendering one title in one library become one collection.
- **AI web search ranking.** A found title is credited to the watches whose search found it (Exa: the
  searches that listed it; SearXNG: searches whose articles name it, else the watched title the AI chose it
  for; native search: not credited, because crediting made rows less accurate in a test against what
  people went on to watch). SearXNG asks the AI for one extra word per title. Run details shows the share of
  picks the AI search found.
- **Request tag layers.** `requests.auto_user_tag` replaces the slug-per-person clutter automatic tagging
  dropped in 2026-07. A title the Arr already tracks is skipped by `add_movie`/`add_series`, tags included.
  Reconcile matches movies on tmdbId and shows on tvdbId.
- **Request fields.** `poster_path` is a path, not a URL, because the image host and size buckets are TMDB's to
  change. Both it and `overview` ride in the same TMDB list response and cost no extra call.
- **Show request monitor.** Sonarr's `future`, `existing` and `recent` each monitor nothing on a show the server
  doesn't have yet, so they are not offered. On the Sonarr route a count of 1 is Sonarr's own
  `firstSeason`/`lastSeason`; above 1 Shortlist sends `monitor: skip` with each season marked (measured on
  Sonarr 4.0.20).
- **`pin_top`.** Replaced by Position. It asked Plex to move the row to the very top, the one move that can
  collapse a library's shelf order. The row editor converts it to a per-library Top on the next save.
- **Position by slug.** A title names one account's copy of a per-person row, so rows are anchored by slug.
  Rows are applied in dependency order.
- **Placement per audience.** Placement decodes to Plex's promotion flags: `promotedToOwnHome`,
  `promotedToSharedHome`, `promotedToRecommended`. When a run can't map an existing collection back to its
  row, it keeps the audience's Home flag for that run and never the Recommended shelf.
- **Seasons table.** Columns: `slug`, `name`, `emoji`, `rule_kind`, `month`, `day`, `nth`, `weekday`,
  `easter_offset`, `lead_days`, `after_days`, `tags`, `genre`, `excluded_genres`, `collections`, `picks`,
  `preset`. `show_days` was migration 0088, which stored every row as `[]`.
- **`plex-safety rule 1`.** Showing a row re-merges every account's share filters first because somebody may
  have joined while the row was hidden.

## api.md

- **Sign-in and `/link`.** Without the plex.tv check a friend with a share could link the PMS and become the
  instance's owner.
- **Privacy status.** An exclude stored behind a `|` is ignored by Plex (#116). plex-safety rule 11 forbids
  guessing an answer for the Collections tab.
- **Watching account.** Snapshots exist as a list because an undo is otherwise reachable only from the
  response of the transfer that created it, and the queue exists so work survives a request timeout. Snapshots
  an undo took are excluded: restoring one re-applies the transfer without the copied play events.
- **Pick poster.** Proxied from the PMS because only one of the four `Pick` construction sites carries a
  `poster_path`; no new column, migration or backfill.
- **`/api/seasons`.** Replaced `GET /api/collections/seasons`.
- **`unstarted_only`.** Earlier revisions of this page cited a `recommendations.watched_show_pct` setting that
  never existed. The finished bar is `EngineConfig.watched_show_pct`, fixed at 0.8.
- **Jobs.** `watch.reconcile` was 165 of the 197 jobs a 46-user server queued in a day (one per playback stop).
- **Run `cost`.** Tokens are per pool because a per-row figure would be an allocation invented by the API.
- **"Playback tracking is offline".** The 45-minute threshold is long because a container restart takes
  seconds and a Plex restart a minute or two. A socket that connects and drops does not reset the clock,
  because every flap cycle is shorter than the threshold (backoff caps at 120s).
- **Webhook.** Delivery reuses the job queue and its tested retry and dead-letter state.
  `notify.webhook.url` is Fernet-encrypted.
- **Reports.** A real server showed "53 watched, +53 vs previous" the day after its first-ever pick fell inside
  the comparison, hence the null deltas. `overall.landing` uses matured picks because a pick stops being
  creditable once its row drops it. `per_user` sorts by counts: a percentage sorted `1/31` above `3/103`.
  Sorting by `finished` would bury every TV row under every movie row.
- **Deleted rows.** The DELETE re-checks eligibility with `NOT EXISTS` to close a re-create race. `picks` in
  the response counts `picks` and `shared_row_watches` rows (name kept for wire compatibility).
  `deliveries` is untouched because clearing it would strand a collection with nothing to clean it up.
- **Support checks.** `tests/unit/test_redaction.py` is where a newly found leak shape is pinned (`%2F`, then
  `%252F`, then a `plex.direct` hostname with the id embedded). The report body never prints nicknames
  (pinned by `TestNoDisplayNameReachesTheReport`); `redaction.py` knows the server's host and machine id, not
  people. A "Masked" column once overstated this. An `anonymise=true` mode existed briefly in 1.2 and was
  removed before release because it governed only two endpoints, not the per-check `text` blocks. `read-as`
  is an allowlist because an arbitrary-URL fetcher behind owner auth would be a port scanner.

## environment.md

- **Subpath mechanism.** The app recognises its own prefix, rewrites asset URLs in the shell it serves and
  publishes the prefix to the SPA so the router and API client use it. A proxy that strips the prefix still
  works because an already-stripped path simply doesn't match. The container's healthcheck requests an
  unprefixed `/api/system/health` on localhost, which keeps working. Leaving the variable unset serves the
  shell's bytes as shipped.
- **Files.** `shortlist.db` also holds the durable plex-account-id to slug map a row's label is built from.
  `secret.key` is Fernet.

## assistant.md

- **Release validation.** Shortlist's HTTP and stdio protocol paths have automated SDK integration tests, but
  hosted ChatGPT and Claude connection screens still need release validation against those clients.
- **Row IDs.** Existing historical IDs remain reserved during upgrades.
