---
title: "Reference: the REST API"
description: "The main Shortlist REST endpoints: sign-in, users, rows, runs, requests, events, reports, the support checks and their responses."
heading: API reference
---

The interactive API docs are off by default. Set `SHORTLIST_ENABLE_DOCS=1` to expose `/api/docs` and
`/api/openapi.json`. The OpenAPI document lists every route; this page covers the main ones.

Assistant connections use the separately authenticated MCP endpoint. See the
[MCP assistant reference](assistant.md) for its tool contracts and permissions, and
[Connect an assistant](../guides/assistant-access.md) for OAuth and local credentials.

## Sign-in and setup

```
POST /api/auth/pin · GET /api/auth/pin/{id} · GET /api/auth/session · POST /api/auth/logout
     Sign-in is owner-only. Once the instance is claimed, the Plex account must match the linked server's owner (403 otherwise). Before it is claimed, plex.tv is asked directly, and an account that owns no Plex server is refused (403). Someone who only has a share on your server can never sign in. If plex.tv can't be reached or answers with something that isn't a resources list, sign-in fails with 503. Known gap: on an unclaimed instance the test is "owns a Plex server", not "owns this one", so someone running their own PMS can claim an instance that has credentials seeded from the environment but no server linked yet. Link your server as step 1 and the window closes
POST /api/setup/probe · POST /api/setup/link · GET/PUT /api/setup/state
     `/link` verifies with plex.tv that `machine_id` is a server the caller's account owns (403 otherwise). The body's `owner_account_id` is only the caller vouching for themselves, and `/servers` lists shared servers alongside owned ones, so the plex.tv check is what stops a friend with a share from linking your PMS. The wizard shows shared servers but won't let you select one
```

## Users

```
GET  /api/users · PATCH /api/users/{id} {enabled?, manage_sharing?, request_tag?, requested_by_tag?, seerr_user_id?, prefs?}. `seerr_user_id` (integer ≥ 0, default 0 = automatic, by the Overseerr account's Plex sign-in) is the Overseerr user a "Your requests" row reads this person's requests from; one account can belong to one person (409 naming the holder otherwise, unless that person has left the server or been removed, which frees it), and `GET /api/settings/overseerr/options` lists each account with its `plex_id`. `requested_by_tag` (string, max 64, default "") is a Radarr/Sonarr tag credited to this person by a "Your requests" row when it fits no row's tag pattern; "" clears it, and a tag two people both claim credits neither. A `prefs` key sent as `null` clears that preference. Only the keys actually present are touched: an omitted key keeps its stored value, so a partial write cannot wipe the rest. · DELETE /api/users/{id} (only for someone plex.tv no longer lists: drops their picks and run history and hides them from the list; keeps the users row and their saved share-filter snapshot, which uninstall restores from; 409 for anyone still on the share) · POST /api/users/sync (shared + Home users from plex.tv, plus the server owner, whom that list never returns)
POST /api/users/set-enabled {enabled} (bulk enable/disable every user at once)
```

`manage_sharing` (default true) is separate from `enabled`. `enabled` decides whether someone gets a row;
`manage_sharing` decides whether Shortlist may edit that account's Plex share filters. When it is false,
Shortlist adds no `label!=shortlist_*` exclusions for that account and removes the ones it added. Every
other account still excludes that person's row label. Changing it rewrites the filters immediately.
`enabled=false` still writes the account's filters unless `manage_sharing` is also false, in which case
nothing is written. The exclusion for a restricted shared row is not removed, and while an account is left
alone, later changes to that row's audience don't reach it. Switching management back on resyncs it. See
[Leaving someone's Plex sharing alone](../guides/people-and-sharing.md#leaving-someones-plex-sharing-alone).

```
GET  /api/users/{id}/rows · PUT /api/users/{id}/rows/{collection_id} {muted?, row_size?, recent_count?, favourite_count?, older_count?} (per-person, per-row: `recent_count` (1-25) overrides how many recent watches the `llm_web` source searches for this person on this row; `favourite_count` and `older_count` (0-10) override how many long-time favourites and older watches it also draws on; null on any field clears it back to the row's own setting. The GET returns each row's effective `recent_count`, `favourite_count` and `older_count`, and the person's `override` values)
GET  /api/users/{id}/history-mix?collection_id= -> {recent, favourites, older: [{title, year, media_type, tmdb_id}], favourite_count, older_count} (this week's mix for that person on that row: the titles its AI web search draws on, read live from Plex, so ask for it on demand. 404 for an unknown person or row; 502 with a redacted message if Plex can't be read)
GET  /api/users/{id}/runs (this person's outcome per run, `status`, `reason` for a non-failing skip, `duration_ms`, their diff and picks) · GET /api/users/{id}/runs/summary -> {included, total} (a run is server-wide, so a person's page shows `included` out of `total`)
GET  /api/users/{id}/outcomes -> [{tmdb_id, media_type, title, row, outcome, percent, watched_at, finished_at}] (what became of each pick delivered to this person, `outcome` is `finished|dropped|bounced|watching`, resolved the same way as on the dashboard)
GET  /api/users/search/titles?q=&media_type=movie|show -> [{tmdb_id, title, media_type, year}] (TMDB's best guess, for the block-a-seed picker)
POST /api/users/{id}/blocked-seeds {tmdb_id, title?, media_type?, year?} · DELETE /api/users/{id}/blocked-seeds/{tmdb_id} -> {blocked_seeds: [{tmdb_id, title, media_type, year}]}
     Titles that must never seed this person's recommendations. The watch stays in their history but stops shaping their picks.
GET  /api/users/{id}/history (recent watches read live from Plex; each item carries `title`, `media_type`, `year`, plus `season`/`episode`/`episode_title` for TV)
GET  /api/users/{id}/watched?q=&media_type=movie|show&library=&limit=&offset= -> {items, total, libraries, last_full_sync_at, synced_titles, dislike_threshold, ratings_trusted, rated_count}
     Search this person's cached watched set, the same set recommendations are filtered against, so
     it can answer "I watched that, why was it recommended?". Unlike `/history` it never touches Plex
     and searches the whole set. Each item carries `watch_count` plus `viewed_leaf_count`/`leaf_count`
     (null for movies) for the "3 of 8 episodes" progress.
     One item per title. A title held in more than one Plex library is cached once per library, and the
     copies are merged into one item whose `libraries` field names the libraries it was found in (empty
     until that person's next sync records it). The merge takes the newest watch date, the summed play
     count, the progress of whichever copy they got furthest through (both numbers from one copy), and
     the lowest rating any copy carries that a person could have typed (a whole number). A fractional
     rating is shown only when no copy carries a typed one. `total` counts titles and `synced_titles`
     counts stored library copies, so they differ on a server that holds anything twice.
     `library` filters to titles held in that library, by its Plex display name. Each result still names
     every library it lives in. The page-level `libraries` lists every library this person has a watch
     in as `{name, media_type}` and is never narrowed by the filter.
     `last_full_sync_at` is null while any library has never had a full read, which means the set is
     incomplete.
     Each item also carries `user_rating`: what this person rated it in Plex, 0-10, or null. The
     page-level rating fields say whether ratings are acting: `dislike_threshold` is the cutoff in force
     (null when `recommendations.use_plex_ratings` is off), and `ratings_trusted` is false when this
     account's ratings look tool-written, in which case none of them are used. `rated_count` counts the
     whole set, not the page.
```

## Watching account (the owner's escape from seeing everyone's rows)

```
GET  /api/watching-account/candidates -> [{plex_account_id, title, protected, already_a_shortlist_user}]
     Plex Home users the owner could move their watching to. The admin account is never a candidate.
POST /api/watching-account/transfer {to_user_id, from_user_id?, dry_run?} -> {planned, applied, unreachable, failed, marks,
     unmarks, offsets_set, offsets_cleared, removals_preview, verify_mismatched, verify_checked,
     shows_cleared, target_unreadable, events_copied, titles_cached, snapshot_id, dry_run,
     source_empty, errors}
     Replicates one account's watch state onto the watching account: the exact episodes, rewatch counts and
     position in anything part-watched.
     `from_user_id` defaults to the owner. Name a different one when the history to copy lives on an
     account you already moved to. It is read with that account's own server token, never the admin's, so
     one person's history can't be copied under another's name. The web page offers this as "Copy the
     history from" once more than one candidate exists.
     The copy mirrors: `unmarks` and `offsets_cleared` count what it removes from the target because the
     source account hasn't watched it. Always dry-run first: `removals_preview` names up to 50 of them.
     A snapshot of the target is taken before the first write; `snapshot_id` is what `/undo` needs.
     `unreachable` counts titles in libraries that account can't see (the PMS 404s). That is normal. `failed` counts writes that raised (a timeout, a 500) and stay in `verify_mismatched`.
     `verify_mismatched` comes from re-reading the target afterwards, so it reports what landed, not what
     was sent.
     `source_empty` means the source account has nothing watched, as distinct from `planned: 0`, which means
     the two already match.
     `shows_cleared` counts show rows un-scrobbled because every episode was removed. `target_unreadable`
     lists libraries the target can't see. That isn't a failure, but it makes the snapshot partial, so undo
     is refused for it.
GET  /api/watching-account/snapshots -> [{id, user_id, username, taken_at, entries, complete}]
     Transfers that can still be undone, newest first. Snapshots an undo took are excluded.
     `complete: false` means a library was unreadable when it was taken, so restoring from it could remove
     watches it never recorded.
POST /api/watching-account/undo {snapshot_id, dry_run?} -> (same shape as /transfer)
     Restores the watching account exactly as the transfer found it, counts and positions included.
     A second undo of the same snapshot is refused. It mirrors too, so it removes anything watched on that
     account since the copy: dry-run it first and read `removals_preview`. It takes its own snapshot, so an
     undo is itself undoable.
```

## Privacy status

```
GET  /api/privacy/status -> {read_at, summary, accounts[], rows_on_plex, rows_error, error, enforcement, snapshots_kept}
     `snapshots_kept` counts the saved pre-Shortlist sharing settings uninstall restores from. It is read
     from the database, so it is reported even when plex.tv can't be read.
     What can be verified about row hiding right now for an ordinary shared account, rendered at /privacy.
     It reports three things, each a live read: that each exclude sits in the filter where Plex applies it
     (an exclude stored behind a `|` is ignored by Plex), that the rows exist on the PMS now, and that Plex
     was applying them on Home for the accounts a run spot-checked (naming the run and when).
     It does not claim anything outside Home, anything for a parental-profile account (plex.tv refuses the
     write), anything about the owner (no share exists, a Plex limitation), or "all clear" from a check
     that didn't run or a read that failed.
     Verdicts rank: unreadable > rows_unknown > missing > filter_unreadable > not_enforced > unhideable >
     clean. A missing rule outranks a measured exposure because the next run fixes it, where an exposure
     needs you to change something in Plex. `filter_unreadable` (account state `unreadable_filter`) is a
     filter Plex itself fails on, a label with a raw `&`, which no run fixes until you rename the label.
     Every cell is a live read or the words "not checked".
```

## Rows

```
PATCH /api/collections/{id} {dry_run: true} · DELETE /api/collections/{id}?dry_run=true
     Preview what an edit would do to Plex before it does it. On PATCH this matters most: narrowing a
     row's media or libraries deletes its collections in the libraries it no longer covers. The response
     carries the projected plan plus `preview_incomplete`, which separates "this edit removes nothing"
     from "the libraries couldn't be read, so it is unknown".
     `dry_run` is rejected with 422 on POST, because creating a row has nothing to preview.
POST/PATCH /api/collections: `ai_instructions: {mode: "default"|"add"|"own", text}`
     Per-row instructions for AI web search. `default` follows the server-wide `llm_web.instructions`
     setting, `add` appends the row's text after it, `own` uses only the row's text. `text` is up to 2000
     characters. `add` or `own` with no text is rejected with 422 "Write the AI instructions, or choose
     Use the default."
POST /api/ai/web-prompt-preview {ai_instructions?, server_text?} -> {backend, system, builtin_guidance, builtin_template, inert}
     What AI web search would be told, without searching or saving anything (owner only). `builtin_template`
     is `builtin_guidance` with `{count}`, `{year}` and `{last_year}` left unfilled. `inert` is true when the
     instructions would have no effect: no AI provider is configured, or the backend is native and the
     provider can't search the web itself.
GET  /api/picks/{rating_key}/poster -> image bytes
     A pick's artwork, proxied from the PMS. Owner-gated. It refuses any thumb path that is not on this
     server.
GET  /api/seasons -> [{slug, name, emoji, description, builtin, rule, rule_label, next_dates, next_windows, lead_days, after_days, preset, tags, genre, excluded_genres, collections, picks, used_by}]
     Every season in calendar order (owner only). `rule` is
     `{kind: fixed|nth|easter|month, month, day, nth, weekday, offset}`; `rule_label` is it in words ("4th Thursday of
     November") and `next_dates` the next two dates it falls on. Built-ins have empty sources and null
     `lead_days`/`after_days` (they follow the row's). `used_by` lists the rows that tick the season.
     For `month`, `next_dates` anchors each showing on its last day and `next_windows` gives the two exact
     `{start, end}` calendar-month spans, including leap days. Other rules return `next_windows: []`.
GET  /api/seasons/presets -> [{key, label, category, description, preset, name, emoji, rule, lead_days, after_days, tags, genre, excluded_genres, collections, picks, note}]
     The ready-made seasons not yet added. `category` is `holidays`, `film_days` or `spotlights`;
     `description` explains the theme. `label` carries the region ("Thanksgiving (US)"); `name` does not.
POST /api/seasons (a season body: `name`, `emoji`, `rule`, `lead_days`, `after_days`, `tags`, `genre`, `excluded_genres`, `collections`, `picks`, optional `preset`) -> 201 season
     A `month` rule shows for the whole selected month; its stored `lead_days` and `after_days` are zero.
     Creating a preset saves the season for the server; updating a row's `seasons` is a separate request.
PUT  /api/seasons/{slug} -> season · DELETE /api/seasons/{slug} -> 204
     Refused with 422 and a plain-English `detail`: a bad date rule (29 Feb included), no tag, collection
     or film, a name another season already has (case-insensitive, built-ins included), or a name and emoji
     that would title a row named after its season (`{season}`) like another row it can share a library
     with, the detail names the rows. Built-ins return 403 on PUT and DELETE. DELETE unticks the season in
     every row and returns 409, naming the rows, when it is a row's only season. The slug never changes on
     PUT. A PUT that moves the season's dates, or a DELETE, re-applies today's visibility to the rows whose
     answer for today changes.
POST /api/seasons/preview (a draft season body, plus the row's `media`: `movie`|`show`|`both`, default `both`, and `library_keys`, default every library) -> {next_date, rule_error, total, movies, shows, from_tags, from_genre, from_collections, from_picks, per_tag, per_collection, sample}
     How many of the draft's titles the row can draw, of its media type, in its libraries, split by
     source, plus up to 10 titles. `movies`/`shows` split `total` by type, and are null for a type the row
     builds in no library of. An invalid rule returns 200 with `rule_error` set. 503 without a TMDB
     key or before Plex is connected; 502 when either fails.
     Counts precede row filters and shared-row watcher thresholds; they do not promise a full delivered row.
POST /api/seasons/next-date (a date rule: `kind` `fixed`|`nth`|`easter`|`month`, `month`, `day`, `nth`: 1-4, or -1 for the last, `weekday`: Monday=0, `offset`) -> {next_date, next_windows, rule_error}
     When the rule next falls, as an ISO date on the server's clock. Worked out from the rule alone, no
     Plex or TMDB call, so it still answers when a preview can't. An invalid rule returns 200 with
     `next_date` null and `rule_error` set. For `month`, `next_date` is the month's last day and
     `next_windows` supplies the next two complete `{start, end}` spans; other rules return `[]`. Owner only.
GET  /api/seasons/tmdb-tags?q= · GET /api/seasons/plex-collections?q= · GET /api/seasons/library-search?q=
     Search TMDB keywords, the PMS's collections (read only; each with its library's `media_type`), and the
     libraries' titles. A `q` under 2 characters returns `[]` without asking anyone.
GET/POST /api/collections · PATCH/DELETE /api/collections/{id} (incl. `request_tag`, `candidate_sources`, `library_keys`, `max_seeds`: how many watched titles the row is built from (1-100; null inherits the engine default of 30), `max_runtime`: longest title in minutes (1-600; a film's runtime, a show's episode runtime), `min_year`/`max_year`: release-year range (1870-2100, either end optional; `min_year` later than `max_year` is refused with 422, and a PATCH is checked against the stored other end too), `min_rating`: lowest TMDB rating (0-10; 0 is the same as no limit); all null (no limit) by default, PATCH null clears one, a title whose value TMDB doesn't know (or whose lookup failed) is kept, a title TMDB has no votes for is dropped once `min_rating` is above 0, a show's year is its first-air year, and changing one rebuilds the row on its next run; they also apply to watch-again rows and the newcomer fallback picks, and request demand follows year and rating but not runtime; the editor offers them on picked, because-you-watched and watch-again rows only, `favourite_count` and `older_count`: how many long-time favourites and older watches the row's AI web search draws on besides the recent ones (0-10 each; null inherits `recommendations.favourite_count` / `recommendations.older_count`), `recency`: how much a title's release date counts when ranking it for this row (-1.0 to 1.0: negative leans older, 0 ignores age, positive leans newer; null inherits the global `recommendations.recency`), `cold_start`: what the row does for someone below `recommendations.min_history` (`popular` | `skip`; null inherits the global `recommendations.cold_start`), `fallback_name`: what to call this row for someone whose name can't be filled in, such as a `{top_seed}` row for a person with nothing watched. `""` (the default) means the row is not built for them. A value containing `{top_seed}` is refused, `seed_window`: how many recent watches a one-title row cycles between, one per run (1-20, default 1 = always their most recent; no global to inherit), `pick_order`: how the delivered collection is ordered (`best` | `rating` | `newest` | `shuffle` | `new_first`: titles that arrived this run lead | `rotate`: the front advances by one title a day, default `best`), `show_days`: which days the row appears, as ISO weekdays 1=Mon..7=Sun (`[]` = every day; values outside 1-7 are refused, and the list is stored sorted and de-duplicated), `seasons`: the seasons a seasonal row follows (the built-ins `valentines` | `halloween` | `christmas`, or the slug of one of your own seasons, see `/api/seasons`; `[]` = not seasonal; stored de-duplicated in calendar order, unknown slugs refused), `season_lead_days` (0-90, default 30) and `season_after_days` (0-30, default 0), how many days before and after each built-in season's day the row shows (your own seasons carry their own timing). A name using `{season}`/`{season_emoji}` is refused on a row with no seasons. The list response carries read-only `preview_titles`: up to four `{rating_key, title}` from the row's latest real delivery, best rank first, `[]` for a row never built. The response also carries read-only `shown_today`, resolved on the server's clock (false outside a seasonal row's seasons), and `season_status` (`{showing, next}`, each `{slug, name, emoji, starts, ends}` or null; null for a row with no seasons), `hub_anchor`: per-row shelf-placement override, and `poster`: custom row artwork {mode: ""|upload|generate, title, subtitle, style}. A top-level field the row body does not declare is refused with 422, so a misspelt setting can't save as a no-op (fields inside `poster` and `hub_anchor` are not checked this way))
GET  /api/collections/{id}/effectiveness -> {delivered, watched, finished, first_delivered_at, matured_days, matured, per_library} (has this row landed? `matured` is null until picks are old enough to judge. A pick counts as a hit only if watched while the row was still showing it, so a newer row is reported as "too early")
     `finished` accompanies every `watched` here too, including per library.
     `rewatch` (bool, default false) makes a rewatch row: already-finished titles are ordered first and unwatched ones only fill what is left.
     `watched_pct` can't express this, because it is a ceiling that permits finished titles without preferring them. A rewatch row's finished titles come from the person's own history
     in that library (favourites by their Plex rating, then titles close to tonight's taste, then longest unseen), and its candidate pool supplies
     only the unseen top-up.
     `rewatch_cooldown_days` (int 0-365, default 30) leaves out anything finished within that many days, on a rewatch row only; 0 disables it.
     `requests_row` (bool, default false) makes a "Your requests" row: the titles this person asked for in Overseerr, or that carry their requester
     tag in Radarr or Sonarr, that are on Plex and unwatched, newest arrival first, with no candidates, curation or padding. The sources are
     whichever of Overseerr, Radarr and Sonarr have a URL and key in Settings → Connections, whatever `requests.*` says. Refused (422) with
     `build: "shared"`, with `rewatch`, or with `seasons`. PATCH validates the merged row, so none can be reached one field at a time. A person
     with nothing ready in a library has that collection removed, and only on a run where every source was read in full.
     `requests_window_days` (int 0-3650, default 90) drops titles that arrived more than that many days ago; 0 keeps every title until watched.
     `requests_tag_pattern` (string, max 128, default "") credits Radarr/Sonarr tags matching the pattern to the person it renders for: it must
     contain `{username}` (their Plex username) or `{name}` (their Shortlist display name); matching is case-insensitive with spaces read as
     dashes. Overseerr's own `<user id>-<username>` tags are read regardless, and a tag two people render to credits neither.
     `description` (string, max 2000, default "") is the collection's Plex summary, filled per collection with `{user}`/`{library_name}`/`{top_seed}`.
     `sort_title_prefix` (string, max 64, default "") makes the collection's Plex sort title the prefix plus the row's current name; it orders the
     library's Collections tab, not Home. "" on either leaves that field on Plex alone, and whitespace alone is stored as "". Both reach Plex on the
     row's next run, written locked, replacing whatever the field held. Clearing one (or a `{top_seed}` description rendering empty) blanks and
     unlocks the field, but only while Plex still holds exactly what Shortlist wrote, so a value a person or another tool set since is never wiped. A value from before
     Shortlist set the field is not restored.
     `unstarted_only` (bool, default false; accepted on any row that can hold shows) drops every series the person has started, however little of it.
     It only changes anything on a row whose `watched_pct` is above 0: such a row caps finished titles and so still admits a series someone is three
     episodes into. At `watched_pct` 0 the row already excludes started series (see
     [What "already watched" means for a show](concepts.md#what-already-watched-means-for-a-show)), so the flag does nothing. Refused for `media: "movie"`, where any view is already a finish.
     The finished bar is fixed at 0.8.
     Two combinations are refused (422): `rewatch` with `unstarted_only` (they ask for opposite things), and `unstarted_only` on a `media: "movie"` row. PATCH validates the merged row,
     not just the fields sent, so neither pair can be reached one field at a time.
     A row's title (its `name_template`, else `name`, and its `fallback_name`) must not match another row of the same build that could build in
     one library with it, refused with 422, naming that row. Rows whose `media` types never meet, or whose `library_keys` are both set with no key
     in common, may share a title; an empty `library_keys` counts as every library of its type, including ones added later. PATCH re-checks when
     `media`, `library_keys` or `build` change, and refuses only a clash the row did not already have.
GET /api/themes/capabilities -> {ai: bool}
     Whether an AI provider is set. The AI row editor hides the half that needs one when it is false.
GET /api/themes/prompts -> {guidance, mechanics}
     What the AI is told when it writes a theme: the editable guidance and the locked mechanics.
POST /api/themes/preview {brief?, change?, media: "movie"|"show"|"both", current_theme_id?, collection_id?, guidance?}
     -> {draft, stats: {named, resolved, in_library, after_rules, unwatched_median}, diff, tokens}
     Asks the AI to write a theme from `brief` (required), or, with `current_theme_id`, to refine it by
     `change` (required). A refinement keeps the stored description: it goes to the AI as context and comes
     back unchanged in `draft.brief`. The AI names each title as a movie or a show, and only that kind is
     looked up; a title with no kind is left out. Every title is checked against TMDB and the library, and
     the limits apply to the titles your libraries hold (an AI row never requests a missing one). A
     refinement keeps the theme's tags and genres, hand-added ones included, unless the AI says to drop
     them. `diff` is null for a new theme, and lists added and removed titles, tags and genres with
     before and after title counts. Saves nothing. A paused row is refused with 409. `guidance` is up to
     4000 characters; empty keeps Shortlist's.
POST /api/themes {draft, tokens?, collection_id?, stats?} -> theme · PUT /api/themes/{id} (same body) · GET /api/themes/{id}
     Stores a theme (`name`, `emoji`, `brief`, `origin: "ai"|"manual"`, `media`, `tags`, `genres`,
     `excluded_genres`, `collections`, `picks` up to 200, `rules`). `tokens` is what the AI call cost and is
     added to the theme's and the row's running totals; 0 for a hand edit.
POST /api/collections/{id}/ai-pause {paused: bool} -> row
     Pause or resume an AI row's AI. A paused row keeps its theme and keeps building from it; the theme
     endpoints answer 409 until resumed. 422 for a row that is not an AI row.
Row fields: `theme_id` (the AI row's stored theme, null for other rows), `ai_paused`, `ai_tokens` (tokens spent on this row).
     Explore and over-time fields, AI rows only (422 on any other row; clearing `theme_id` resets them):
     `theme_mode` (`"fixed"` default, or `"explore"`), `explore_brief` (up to 500 characters, default `""`),
     `theme_days` (1-90 or null for 7), `refresh_share` (share of picks swapped on a refresh, above 0 and up to 1;
     null keeps two thirds, so swaps a third), `repeat_cooldown_days` (1-365; null is off), `avoid_rows` (slugs of
     other per-person rows to keep out; null is none).
GET /api/collections/{id}/theme-rotation -> {mode, days, targets: [{user_id, name, current, next, started_at, next_due_at, history}]}
     Where each person's Explore rotation stands. `current` and `next` are `{theme_id, name, emoji, started_at, due_at}`
     or null; `history` is their last six earlier themes, newest first. 404 for a row that is not an AI row.
PUT /api/collections/{id}/up-next {user_id, theme_id} -> theme ref
     Points a person's Up next at a saved theme, replacing any queued. Changes nothing on Plex. 422 unless the row is on Explore.
POST /api/collections/{id}/up-next/regenerate {user_id} -> theme ref
     Writes a new Up next theme for one person now, with one AI call. 409 while the row's AI is paused, 422 without
     an AI provider or when the row is not on Explore.
POST /api/collections/{id}/rename {name_template?, old_template?, dry_run?} -> text/event-stream (renames this row's collections on Plex: one `rename` event per person, then a `done` event; `old_template` is the title the row rendered as before, which is what tells this row's collection apart from the person's other rows; `dry_run` previews and writes nothing)
POST /api/collections/{id}/cleanup {dry_run?} (remove this row's Plex collections for everyone; dry-run previews)
POST /api/collections/{id}/poster/upload (multipart image) · GET/DELETE /api/collections/{id}/poster/image (serve/remove uploaded artwork) · POST /api/collections/{id}/poster/preview {title,subtitle,style} -> generated sample image
```

## System, jobs and libraries

```
GET  /api/system/version -> {current_version, latest_version, update_available, install_type, git_sha, git_branch} (owner-gated; `git_sha`/`git_branch` identify which build a `:dev` image is, and are empty on a source checkout)
GET  /api/system/image-provider -> {capable, provider, reason} (can the AI provider generate poster images, drives the row editor's Generate gate)
GET  /api/system/logs?level=&q=&limit= (parsed + redacted log lines) · GET /api/system/logs/download (all log files as a zip; credentials, addresses and this server's machine id removed, the live view above strips credentials only, since it renders on the owner's own screen where the address is what makes a line readable)
GET  /api/system/libraries -> [{key, title, type}] (the server's Plex libraries, for the row editor)
GET  /api/system/backups -> [{name, size_bytes, created_at}] · POST /api/system/backups -> {name, size_bytes} · POST /api/system/backups/restore {name} -> {restored, message, privacy_note} (queues the restore; it is applied when the container next starts, before anything opens the database, after a pre-restore copy; one still waiting a day later is dropped) · GET /api/system/backups/restore -> {pending: {backup, requested_at} | null} · DELETE /api/system/backups/restore -> {pending: null} (cancels the waiting restore)
GET  /api/system/jobs?kind=&limit=&before_id=&status=&exclude_routine= -> [{id, kind, payload, result, status, attempts, max_attempts, detail, error, created_at, started_at, finished_at}] (background maintenance history, newest first; `kind` narrows it to one job type, which is how the Jobs page shows a single job's own history; `status` narrows it to one of `queued`/`running`/`done`/`failed` and anything else is refused with 422 rather than ignored, the Jobs page's "N failed" badge counts every failed job; `exclude_routine=true` drops the high-volume automatic kinds unless they failed, `watch.reconcile` alone is one job per playback stop, so it is what the header's activity feed passes and the Jobs page does not; runs have their own page)
GET  /api/schedule -> {jobs[{kind, label, setting, cron, using_default, default_cron, optional, writes_plex, next_run}], rows[{cron, rows[], next_run}]} (everything on a timer, with rows grouped by shared cron: one trigger builds all of them). `cron` is the effective one with defaults resolved; `default_cron` is the built-in it falls back to when nothing is stored, and `using_default` says whether that is what it is running on. Read-only: crons are edited through PUT /api/settings and PATCH /api/collections
GET  /api/system/jobs/catalog -> [{kind, label, description, manual, trigger, scheduled, next_run, last, total, queued, running, failed}] (every job Shortlist can run, with its schedule, its tallies and its most recent run; the Activity → Jobs tab renders from this)
POST /api/system/jobs {kind, payload?, background?} -> the job after an inline drain, or as soon as it is queued when `background` is set (the Activity → Jobs tab uses that and polls, so a slow job can't end in a proxy timeout). Only `sync.users`, `sync.history`, `sync.check`, `privacy.sync`, `backup.take`, `maintenance.prune` (retention trim of old runs, picks, log lines and expired caches, does nothing on Plex) and `rows.visibility` (puts each row on the shelves its own day schedule asks for; a row on its day off is hidden and its collection kept, and filters are re-merged before anything is shown) may be triggered by hand. All of them are passes that take no target. The rest are queued by the mutation that knows their target and are rejected here with 422: `user.cleanup` (someone turned off), `user.hide`/`user.restore` (paused/un-paused), `row.reconcile` (a row deleted, switched off, narrowed to fewer libraries, or with someone dropped from its audience). Queued work waits for any run in progress, is retried with backoff, survives a restart, and raises a notification if it gives up
GET  /api/system/libraries/{key}/collections -> [{title, on_shelf}] (a library's foreign managed collections, the title-anchor choices for row placement; Shortlist's own are excluded, since a row is anchored to another row by slug via `hub_anchor[library].row`. `on_shelf` is false only for a collection Plex reports as promoted nowhere: it has no position to sit next to, so it can't anchor anything and the editor greys it out. Plex's own built-in hubs are always true)
GET  /api/system/owned-collections -> {collections:[{library,title,label,rating_key,kind,slug,orphan}], total, orphans} (cleanup audit: every shortlist-labelled collection on Plex, drift-flagged, independent of the database)
```

## Runs

```
GET  /api/runs?limit=&collection=&before_id= (newest first; `before_id` pages backwards; every run carries `privacy`: `{can_see_others, unreadable_filters, filters_not_enforced}`, the accounts that run found able to see other people's rows, whose filter Plex cannot read, or whose filter Plex is not applying. `privacy` is null when the run did not measure who can see what, and always null for a dry run, which builds nothing to check; each of the last two lists is null when that check did not run and `[]` when it ran and found nothing. Reporting only: a finding never changes `status`) · GET /api/runs/summary · GET /api/runs/{id} (each user carries `status`, `error`, `reason`: why a `skipped` user built nothing, `has_trace`, and `cost`: that person's timing and token spend for this run, `null` on a run recorded before this was measured (render it as "not recorded"); when present, `{setup_ms, rows: {row_slug: {duration_ms, blocked_ms}}, pools: [{label, tokens, exa_searches, duration_ms, rows}]}`: `setup_ms` and `pools` are the person's shared spend (history fetch and candidate gather), repeated across every row because it belongs to none of them; each row's `duration_ms` is wall-clock including `blocked_ms` (time waiting on the shared Plex write lock at concurrency above 1), so its own work time is `duration_ms - blocked_ms`; tokens are reported per pool because AI spend happens in the candidate gather and pools are shared between rows; `pools[].rows` names every row slug that drew on a given pool) · GET /api/runs/{id}/users/{user_id}/trace -> {username, display_name, status, error, reason, trace, breakdown} (the full per-person pipeline trace. History (with true distinct-title watched totals per library, split by media type) / seeds with each seed's weight ingredients, each source's queries+returns tagged with their fate (kept / already_watched / not_in_your_libraries / excluded_genre / lost_ranking_cutoff), the web-search/RAG prompts, resolved vs. hallucinated titles (the AI's resolved proposals carry the same fate so the UI marks each kept vs. dropped), plus `error`/`reason` for a failed or skipped person and `breakdown` (the delivered picks per library); a cold-start user carries a trace too (their thin history + a synthetic `cold_start` source), so `has_trace` is set and the "How we picked" page renders for them; fetched on demand, `trace: {}` on runs predating the feature) · GET /api/runs/{id}/rows/{slug}/trace (the same pipeline trace for one shared row, whose title is served as `username`/`display_name`; `{}` on a run recorded before shared rows were persisted) · GET /api/runs/{id}/log?after_seq=&format=json|text (the run's activity feed, kept in `run_log_lines` so an older run still has one; `after_seq` returns only what is new, `format=text` is the download) · POST /api/runs {user_ids?, collection_ids?, dry_run?} · POST /api/runs/{id}/cancel · DELETE /api/runs (permanently clears the run list and step-by-step logs; keeps Plex rows, saved picks, watched-pick counts and the separate delivery records needed for future watch tracking and row cleanup; 409 while any run is queued or running, wait for it to finish)
```

Every run carries a `stats` object, written when it finishes. The keys most worth reading:

- `users_ok`, `users_error`, `users_skipped`: people built, failed, and skipped without error.
- `titles_added`, `titles_removed`: titles that entered or left everyone's rows this run.
- `rows_swept`, `shares_updated`: rows removed because Plex could not hide them, and share filters written.
- `titles_requested`: titles sent to Radarr, Sonarr or Overseerr. `requests_queued` is how many a run
  chose to hold for approval, and `requests_waiting` is the part of that which really sits in the Requests
  inbox now (the rest was already requested or already in the library). `requests_wanted`,
  `requests_pool`, `requests_examined` and `requests_lookups` say how many candidates were wanted,
  pooled, looked at and looked up, `requests_by_row` splits that per row, and `requests_warnings` lists
  anything a source reported.
- `llm_tokens`, `llm_output_tokens`, `llm_tokens_by_step`, `exa_searches`, `exa_cache_hits`: AI and web-search
  spend.
- `promotion_blockers`, `error`, `dry_run`: why nothing was promoted, the run-level error, and whether it
  was a dry run.
- `unhideable_rows`, `unreadable_filters`, `filters_not_enforced`, `privacy_unchecked`,
  `privacy_write_failed`, `privacy_left_alone`: the privacy findings behind a run's `privacy` field. A key
  is absent when the run did not measure it, and `{}` or `[]` when it measured and found nothing.

## Catalogs

```
GET  /api/catalogs/settings -> [setting definitions] (every setting Shortlist knows, with its options, numeric range, prerequisites and what changing it affects)
GET  /api/catalogs/templates -> [row template definitions] (the templates Add a row offers, with their creation defaults)
```

Both require the owner browser session. They describe what exists and carry none of your values.

## Requests

```
GET  /api/requests?wanted_by=&wanted_by= (the inbox, pending first then sent then rejected, capped at 500 rows; `wanted_by` repeats one `wanters` username per value and keeps a title any of them wanted, applied before the cap, so picking a name searches the whole history; omitted = everyone) · GET /api/requests/status -> {statuses: {request_id: "downloaded"|"downloading"|"queued"|"unmonitored"|null}, radarr: "ok"|"unreachable"|"off", sonarr: same} (live Sonarr and Radarr status for waiting and sent items; rejected items are skipped. `null` means the app doesn't track it, and `radarr`/`sonarr` report reachability separately so an app that never answered isn't mistaken for one with nothing to say. The list itself makes no Arr calls. The inbox polls this every 10s only while a title is downloading, and every 30s while an app is unreachable; a settled inbox doesn't poll) · POST /api/requests/send {ids, dry_run?} · POST /api/requests/reject {ids} (permanent) · POST /api/requests/restore {ids} (un-reject → back to Waiting) · POST /api/requests/delete {ids} (removable; can re-surface) · POST /api/requests/clear {ids} (hide sent items from the log without un-sending, the tombstone stays so the title isn't re-requested)
POST /api/requests/hold-preview {genres[], tags[]} -> {checked, held[{tmdb_id, title, year, reason, story}], unread} (which waiting movies these TMDB genre ids and tag ids would hold back from automatic sending; the Requests tab's live check before you save. Reads TMDB through the shared cache, saves nothing, and returns 503 without a TMDB key; `unread` counts titles TMDB could not answer for)
GET  /api/requests/row-sources?pattern= -> {overseerr, radarr, sonarr: "connected"|"unreachable"|"off", complete, problems[], seerr_requests, seerr_requesters, seerr_linked, servers[{kind, name, is4k, tag_requests}], tagged_movies, tagged_shows, people[{user_id, display_name, linked, ready}], tags[{label, source: "overseerr"|"pattern"|"override", user_id, display_name, titles, ambiguous}]}
     The "Your requests" row's setup check, behind the Row editor's sources panel and the Users page's Requests column. Read-only: it reads every
     configured source once and writes nothing. `pattern` (max 200) previews an own-tag pattern such as `req-{username}`: the row's Check
     button, and `tags` lists every requester tag found with who it resolved to. `servers` is each Radarr/Sonarr server Overseerr sends to and
     whether its Tag Requests option is on. `complete` is false when a configured source could not be read, with the reason in `problems`
     and that source reported `unreachable`, never a 500.
```

A request candidate carries the Arr's `titleSlug` once sent (`arr_slug` on `GET /api/requests`), so the Sent
log deep-links to its Sonarr or Radarr page. Each candidate also carries TMDB's `poster_path` (a path such
as `"/abc.jpg"`, or `""` when TMDB has no artwork) and its synopsis (`overview`, `""` when TMDB has none or
the row predates the field). Both backfill on the next run that re-surfaces the title. A title on an Arr
import-exclusion list is flagged `excluded` and never auto-sent. **Clear** (`POST /api/requests/clear`)
hides a sent entry with a `hidden` flag and keeps the record that stops a still-downloading title being
re-requested.

Manual sends, scheduled acquisition and assistant sends share durable title reservations. A
reserved or uncertain title cannot be sent again through a different path or by deleting its inbox
entry. Conflicting manual sends return `409`. The owner can inspect and release a terminal claim
after checking the destination service:

```
GET  /api/requests/acquisition-claims?limit=100&offset=0 -> {items, next_offset}
POST /api/requests/acquisition-claims/{claim_id}/release {review_token, expected_status: "outcome_unknown"|"succeeded", checked_destination: true} -> {id, status: "released"}
```

These recovery routes require the owner browser session; release also requires CSRF. A changed
review token/status or an active claim returns `409`. Releasing a claim sends nothing.
See **Requests → Acquisition checks needing review** in the browser.

## Events and notifications

```
GET  /api/events (SSE) · GET /api/events/log?scope=&scope_prefix=&plex_writes=&limit=&before_id= -> [{id, ts, level, scope, message}] (audit feed; `before_id` pages backwards as a cursor, since events are appended while you read. `scope_prefix` matches scopes that start with it (case-insensitive on SQLite); `plex_writes=true` keeps only the scopes that record a write to Plex or plex.tv, dry-run previews included, they carry `message.dry_run: true`. Filters combine)
GET  /api/notifications -> {items[]} · POST /api/notifications/dismiss {id} (dismiss one alert)
GET  /api/notifications/whats-new -> {version, releases[{version, url, published_at, notes}]} · POST /api/notifications/whats-new/seen {version}
     The release notes the owner has not read since upgrading, newest first, taken from the GitHub releases. Empty on a fresh
     install, on a downgrade, and once closed. `seen` records the newest release the dialog showed and never moves backwards;
     a version newer than the running build is refused (422).
     One notification is "Playback tracking is offline", raised when the PMS notification socket has been unreachable for 45+ minutes.
     It can't be dismissed (like "Runs are paused"), clears itself on reconnect and raises again on a new outage.
     A dropped socket is normal: the listener retries indefinitely, backing off from 5s to 120s. A connection has to
     survive 60s to count as recovery. An unreachable but configured Plex counts as an outage; an install that
     hasn't finished setup doesn't. The failure is silent: finished watches are still credited, and what stops is the
     partial-watch signal, which only the live socket can see.
     Another is "A scheduled job didn't run" (several at once read "N scheduled jobs didn't run"), raised when a
     scheduled job was skipped for starting too late, typically because Shortlist was busy at that moment. It can be
     dismissed, covers the last day, and a later miss shows it again. The job runs again at its next scheduled
     time. Row runs are never skipped for starting late, so this only names the other timers.
     The audit feed (`/api/events/log?scope=`) records each such skip as `schedule.missed` (warning) with `job`
     (the job id), `name` (its label on the Activity → Jobs tab, when it has one), `scheduled_for` (when it was due, UTC)
     and `late_by_s`. The scopes below describe what a pass did to Plex. Each of these can come from a run
     (carrying its `run_id`) or from a background job, which carries `job` (`privacy.sync`, `user.restore`,
     `rows.visibility` or `sync.check`) and a null `run_id`: `run.privacy_sync` (info, one per share filter
     written, with the account and each field's before and after), `run.sweep` (warning, rows deleted because
     no share filter could hide them), `run.demote` (info, rows taken off Home, each with the reason it was
     taken off) and `run.orphan_delete` (warning, orphaned rows deleted because their label names no one
     Shortlist knows).
```

## Outgoing notifications

```
Settings -> Connections -> Webhook (`notify.webhook.url` / `notify.webhook.auth_header_name` /
`notify.webhook.auth_header_value` / `notify.webhook.enabled` / `notify.webhook.events`).
     Each event in `notify.webhook.events` POSTs generic JSON
     {source, version, id, severity, title, message, event, path, sent_at}, plus `content` and `text`
     carrying "title\nmessage", the fields Discord and Slack each require, to one webhook.
     Events: run.started, run.finished, run.partial, run.failed, run.stopped, job.started,
     job.finished, job.failed, job.skipped, privacy.exposure, requests.waiting, update.available ("test" for the
     button). Default ["run.failed", "privacy.exposure"]; an unknown name is a 422.
     Dry runs and dry-run jobs send nothing. job.started/job.finished skip routine jobs (watch.reconcile)
     and retries, a scheduled privacy.sync never sends job.started, and one that changed nothing never
     sends job.finished. job.failed means out of retries. job.skipped is a scheduled job APScheduler dropped
     for starting too late. notify.send never reports on itself.
     privacy.exposure is a count of accounts, never names, repeated at most once a day while true.
     requests.waiting is sent after a run when more titles wait than last time; update.available once
     per version. No message carries a person's name, a job's detail, or a job's error.
     Delivery uses the job queue, so retry and backoff apply.
     `notify.webhook.url` is a secret (a Discord or Slack webhook URL is a bearer token in a URL): stored
     encrypted, redacted from `GET /api/settings`, and stripped of its path and query before any error
     text reaches a log, a job error, the audit trail or the support bundle.
     `notify.webhook.auth_header_value` is a secret too, sent as `<auth_header_name>: <value>` on every
     POST when both it and the name are set, and removed from any error text. The name must be a valid
     header name or blank (default Authorization; blank sends no header) and the value printable text
     with no leading or trailing spaces, or the save is a 422.
     The "Send a test" button uses the same code path as a real alert.
```

## Settings and connections

```
GET/PUT /api/settings · POST /api/settings/test/{plex|tautulli|tmdb|llm|radarr|sonarr|overseerr|mdblist|trakt|exa|searxng|keenable|native_search|notify} (a PUT that changes anything also writes a `settings.change` audit event carrying `{changed: {key: {from, to}}, actor: {via, account_id, client}}`: `changed` covers the changed keys only (secrets record `<redacted>` on both sides, long object values are summarised), and `actor` says who: `via` is `browser` or `api_token`, `client` is a truncated User-Agent. No client IP is recorded, because these rows are immutable and the support bundle exports them. Read it back with `/api/events/log?scope=settings.change` to see which thresholds a past run actually used, and what changed them)
GET  /api/settings/defaults -> {key: default} (every setting's built-in default, with secrets and private keys left out; the Settings page uses it to mark a changed value and offer a reset)
GET  /api/settings/arr/{radarr|sonarr}/options -> {quality_profiles, root_folders}
GET  /api/settings/overseerr/options -> {users[], default_user_id} (the instance's accounts, for the "request as" dropdown, each with whether it auto-approves films/shows and whether it belongs to a real person; `default_user_id` is the account the API key itself is, so the UI can resolve "Server default". No profiles or folders, those are Overseerr's own)
POST /api/settings/curator/models {provider?, api_key?, ollama_url?} -> {provider, models[]} (models the provider offers; the body lets the picker list the provider being edited before it is saved, blank fields fall back to saved settings, a redacted key means "use the saved key"; [] = free-text fallback)
```

## Reports and the dashboard

```
GET  /api/report?window=7|30|90|all -> {window, since, first_pick, overall, trend[], per_user[], per_row[], recent[], watch_sync, coverage, runs, requests, top_titles} (what got watched, from picks.watched_at; `overall.viewing_share` = `{watched, from_rows, rate}`, the share of titles enabled people watched in the window that a row of theirs was showing)
     Windowed, default 30 days, with each headline figure carried alongside its previous equal period so the UI can show a change.
     `requests.watched_after_sent` compares a watch against `request_candidates.sent_at`, stamped when the status flips
     to "sent" (rows from before that fall back to `updated_at`).
     `first_pick` is the oldest pick on record (null when there are none). On a young install every window already covers all the data, so 7/30/90/all
     return identical numbers; the UI compares `first_pick` against `since` to say why.
     `first_pick` also gates the comparison: `watched_prev`, `watchers_prev` and every `*_delta` are null unless the previous period is one
     Shortlist was installed for its whole length. The UI says "no earlier period yet".
     `overall.bounced` and `overall.dropped` split the picks that were started and abandoned, by how far they got (under 5%, and past it).
     They come from live playback (`watch_sessions`), not from Plex's watched flag, which can't see a partial play, so both are 0
     until the playback listener has observed some.
     Shared rows count here too. They write no pick rows, so their credits live in `shared_row_watches` and are folded into the same
     per-(person, title) outcome: a title on both a personal and a shared row is one thing that person watched, counted once.
     A shared-row credit needs a play the retained delivery and audience records both agree that person could see at the time;
     Plex's watched flag alone never credits one. Matching uses the delivery interval containing the play's timestamp, including when a play is received after a later row rebuild.
     Clearing or pruning run history preserves current delivery records and future watch tracking; saved recommendations alone do not prove delivery.
     Un-watching in Plex withdraws a credit, but only one that Plex's flag was the sole evidence for. Every sync
     withdraws, so a credit is gone on the next sync after you un-mark. A credit
     backed by observed playback (a live session or a play-log entry) is kept. Credits older than 30 days are left alone. Nothing is withdrawn for someone whose read came back empty, or whose read couldn't be proven complete
     (if one of their libraries was unreadable that night, their credits are untouched).
     Progress is the furthest across all sittings and only moves up, while the credit stays pinned to the first time they pressed play.
     Every figure that counts a watch includes shared rows: `overall.watched`/`finished`/`watchers`, `bounced`/`dropped`, `trend`, `per_user`, `per_row`,
     `top_titles`, `recent` and `requests.watched_after_sent`. The ones that don't are `delivered`, `landing` (a ratio of delivered to watched) and
     `avg_days_to_watch` (an interval that starts at a per-person delivery): a shared row is one
     collection for the whole server, so there is no per-person delivery to count. A shared
     row's `per_user`/`per_row` line therefore shows watched and finished with no "delivered" clause.
     `overall.landing` is the one ratio, computed over a matured cohort: picks delivered in the window and at least 30 days
     old. `per_user` and `per_row` return counts, not rates, sorted by what was watched.
     Each `per_user` entry carries `enabled` (false for someone disabled since); `coverage.users_watched` and its delta count enabled people only.
     Every count comes in a watched/finished pair (`overall.finished`, `landing.finished`/`finished_rate`, and a `finished` on each
     `per_user`, `per_row` and `trend` entry). `overall.finished` carries no `_prev` or `_delta`: this window's
     finishes are counted as of now while the previous window's have had longer to complete, so a steady server would report a decline.
     `watched` is Plex's own flag, which for a series flips on the first finished episode. `finished` is the stricter count: a film played, or a series with every episode watched. See
     [Watched vs finished](concepts.md#watched-vs-finished). Sorting uses `watched`.
POST /api/report/sync -> 202 (kick off a watch-history sync: re-reads every person's watched set from Plex so hit rates and "N titles watched" stay fresh between runs; writes nothing to Plex)
GET  /api/report/engagement?window=7|30|90|all -> {window, people[]} (what people DID with their picks: per person with how far
     each got). Outcomes are per (person, title): finished | dropped |
     bounced (under 5% in) | watching (credited, but no live session ever said how far). `percent` is null where no session observed the play. That is not 0%, and is normal for anything watched before playback tracking was running.
GET  /api/report/deleted-rows -> [{slug, picks, first_seen, last_seen}] (history left behind by rows that no longer exist, biggest first; not windowed)
DELETE /api/report/deleted-rows?slug= -> {cleared, picks, slugs[]} (permanently delete that history; omit `slug` to clear every deleted row)
     Eligibility is recomputed server-side from `collections` against the slugs in `picks` and `shared_row_watches`, so
     naming a live row's slug deletes nothing and returns `cleared: 0`. The DELETE re-checks in the same statement.
     Both `picks` rows and `shared_row_watches` rows are removed (a shared row writes no picks, so its credits are its only
     history). The `picks` field in both responses counts both. `deliveries` is not touched: it records which Plex collection is
     which row, and clearing it would strand a real collection with nothing left to clean it up. Audited as
     `report.clear_deleted_rows`, splitting the total into `pick_rows` + `shared_watches` with a per-slug count.
```

## Health, tokens and onboarding

```
GET  /api/system/health -> {status} (the only unauthenticated endpoint: liveness only, for Docker's HEALTHCHECK; the version is on the owner-gated /system/version)
GET  /api/system/api-token -> {enabled, created_at, token} (owner-gated; token revealable) · POST /api/system/api-token -> {token, created_at} (generate/replace) · DELETE /api/system/api-token (revoke)
GET  /api/setup/servers (Plex server picker during onboarding) · GET /api/setup/state
POST /api/system/uninstall {confirm, dry_run?} -> {filters_restored, filters_skipped[], filters_unreachable[], filters_failed[], collections_deleted[], collections_detail[{library, person, title}], rows_disabled, dry_run, message} (switches every row off and clears its schedules, deletes every Shortlist collection, then restores each account's share filters from its pre-Shortlist snapshot, in that order, so the excludes hiding a row are never removed while the row still exists. `dry_run` previews; the real thing needs the literal string UNINSTALL, and returns 409 while a run is in flight. No single account can stop it: one that has left this server is reported in `filters_skipped`, one that plex.tv's roster omits but Shortlist's records say is here in `filters_unreachable` (worth retrying), and one plex.tv refuses in `filters_failed`. A write plex.tv accepted but that couldn't be verified is still audited, with what was sent)
```

## Support checks ("Have an issue?")

Read-only diagnostics behind `/issue` in the UI. Nothing here writes to Plex, plex.tv or the settings a
run reads. The only mutations are the mode's own switch and the audit rows it leaves.

Every tool needs the owner session and support mode switched on. The mode is off by default and lapses
after 24 hours, because this surface reads share filters and per-person tokens.

```
GET  /api/support/status -> {enabled, expires_at, seconds_remaining}   (owner only; usable while the mode is off)
POST /api/support/enable -> switches the checks on for 24h (audited: events scope `support.enable`)
POST /api/support/disable -> switches them off now
```

Everything below also requires the mode to be on, and returns 403 when it is not. Each response
carries its own fields plus `text`: a fixed-width block, at most 76 columns, that the UI's "Copy for
support" button puts on the clipboard verbatim. Credentials are stripped before anything reaches it,
including from quoted exception messages.

```
GET  /api/support/health -> {checks[{name, ok, detail}], text} (Plex, libraries, tokens, TMDB, AI provider, database, clocks, last run; each probed independently, so one failure shows as a result)
GET  /api/support/title?q= -> {rows[{user, watched_record, viewed_leaf_count, leaf_count, counts_as_watched, cap_pct, delivered[], problem}], flagged[], text}
GET  /api/support/person/{slug} -> {user_type, watched_movies, watched_shows, libraries[{section_key, library, titles_known, ever_read}], never_read[], text}
GET  /api/support/rows -> {rows[{slug, watched_pct, watched_pct_source, refresh_days, refresh_days_source, idle_hold_days, idle_hold_source, rewatch, unstarted_only}], global_watched_pct, text}
GET  /api/support/row-schedule -> {rows[{slug, refresh_days_source, rebuild_every_days, idle_hold_days, idle_hold_source, last_built_at, days_since_built, due}], text}
GET  /api/support/libraries -> {libraries[{key, title, type, items}], error, text}
GET  /api/support/connection -> {users[{user, has_token, libraries_read[], never_read[]}], problems[], text}
GET  /api/support/read-as?user=&endpoint=&section= -> {status_code, total_size, body, sections[], choices[], text}
GET  /api/support/sharing -> {accounts[{user, shortlist_excludes[], other_conditions[], should_hide[], missing[]}], rows_on_plex[], rows_error, missing_excludes_for[], error, text} (measured against the rows that exist on Plex; reports `rows_error` when that read fails or comes back empty while marked rows exist)
GET  /api/support/surfaces -> {rows[{library, title, label, marked, rating_key, recommended, own_home, shared_home}], owner_label, on_owner_home[], on_owner_shelf[], unlabelled[], error, text} (the live Plex promotion flags per row: `own_home` on someone else's row is always a bug, since no share filter applies to the owner; `recommended` on one is the Plex limitation described in [Why you see everyone's rows](concepts.md#why-you-see-everyones-rows-and-the-watching-account))
GET  /api/support/drift -> {ledger_count, plex_count, marked_count, missing_on_plex[], orphans_on_plex[], error, text} (`marked_count` counts rows by their invisible title marker, which tells "the rows were deleted" apart from "their labels are unreadable")
GET  /api/support/pick?user=&title= -> {picks[{row, rank, seed_title, sources, affinity, reason}], text}
GET  /api/support/missing?user=&title= -> {verdict, hits[], run_id, text}
GET  /api/support/funnel?user= -> {stages[{pool, pooled, disposition{}}], delivered, run_id, text}
GET  /api/support/ai?user= -> {provider, model, llm_tokens, by_step{}, error, text}
GET  /api/support/timeline?user= -> {entries[{at_utc, at_local, kind, what}], text}
GET  /api/support/settings-history -> {changes[], last_build_at, change_after_last_build, text}
GET  /api/support/jobs -> {jobs[], counts{}, failed, text}
GET  /api/support/clocks -> {tz, local_now, utc_now, offset_hours, scheduled[], text}
GET  /api/support/database -> {head, tables_present, tables_expected, missing_tables[], indexes, size_mb, text}
GET  /api/support/config -> {settings[{env, key, env_set, secret, value, has_value}], text}
GET  /api/support/errors -> {lines[], total_matched, log_file, text} (the newest WARNING and ERROR log lines, redacted)
GET  /api/support/runs -> {runs[{id, status, trigger, dry_run, started_at, finished_at, stats, people, failed[{user, error}]}], text} (the last five runs and who failed in each)
GET  /api/support/bundle.txt -> text/plain; every server-wide block in one downloadable file
GET  /api/support/report.zip -> the bundle plus every log file, redacted, as one attachment
GET  /api/support/suggestions -> {users[], titles[], libraries[]} (type-ahead for the inputs above; owner-only, never part of a report)
```

### What a report masks

A report masks credentials, IP addresses and this server's machine id in its body, in
every quoted exception and in every log file inside `report.zip`. A URL keeps only its scheme and port
(`https://<host>:32400`). It filters the shapes Shortlist knows about, so it cannot prove nothing
leaks. Log files carry whatever a dependency chose to print, so read a report before posting it.

### Names in a report

The report prints each account's Plex username and slug, so a maintainer can follow
one person through it. The slug is what appears on Plex as `shortlist_<slug>`. Replace them before posting
if you don't want them public. The report body prints no nicknames or friendly names. The log
files bundled in `report.zip` are not filtered for names: a row template containing `{user}` renders as
the nickname, and the rendered title is logged on every delivery.

### `read-as`

`endpoint` is one of `libraries`, `watched-movies`, `watched-shows`, `home-rows`, and `section` is
validated against the keys the PMS just reported. You can't supply a URL. It refuses (409) when a person
has no share token, and never falls back to the owner's token.

### `drift`

`drift` only reports. It refuses to call anything missing when the Plex read itself failed, because a failed
read says nothing about what is on the server.
