---
title: "Reference: the REST API"
description: "The main Shortlist REST endpoints: sign-in, users, rows, runs, requests, events, reports, the support checks and their responses."
heading: API reference
---

The interactive API docs are off by default. Set `SHORTLIST_ENABLE_DOCS=1` to expose `/api/docs` and
`/api/openapi.json`. The OpenAPI document lists every route.

Assistant connections use the separately authenticated MCP endpoint. See the
[MCP assistant reference](assistant.md) for its tool contracts and permissions, and
[Connect an assistant](../guides/assistant-access.md) for OAuth and keys.

## Who can call what

- A few routes [answer without a login](../guides/security.md#login-and-api-access).
- Most routes take the owner's signed-in browser session or the API token (`Authorization: Bearer <token>`).
- Some need the owner's browser session and answer 403 to any request with an `Authorization` header: the
  single sign-on settings, assistant grants and approvals, `/api/assistant/*`, `/api/plans`, `/api/catalogs/*`, and the
  request routes that say so under [Requests](#requests).
- Changing who can sign in (`PUT /api/auth/sso/settings`, `POST /api/auth/sso/connect`) also needs a session
  signed in with Plex.

Changes made with a browser session need the `x-shortlist-csrf: 1` header.

A request body with a field the endpoint does not declare is refused with 422. The season preview and next-date bodies, objects nested inside a season or theme body (such as a theme's `draft`), and assistant client registration ignore extra fields.

## Sign-in and setup

```
POST /api/auth/pin
GET  /api/auth/pin/{id}
GET  /api/auth/session
POST /api/auth/logout
GET/PUT /api/auth/sso/settings
POST/DELETE /api/auth/sso/connect
POST /api/auth/sso/login
GET  /api/auth/sso/callback
POST /api/setup/probe
POST /api/setup/link
POST /api/setup/replace {plex_url, machine_id, owner_account_id, dry_run?}
GET  /api/setup/servers
GET/PUT /api/setup/state
```

Sign-in is owner-only.

- Only the browser that started a Plex sign-in can finish it. `POST /api/auth/pin` needs the `x-shortlist-csrf: 1` header and sets a cookie that lasts 10 minutes. `GET /api/auth/pin/{id}` answers 403 without that cookie.
- Once the instance is claimed, the Plex account must match the linked server's owner (403 otherwise).
- Before a server is linked, with a working `PLEX_TOKEN` set on the container, only that token's account can sign in (403 otherwise).
- Before a server is linked, if the saved Plex token can't be read because `secret.key` is lost, the `PLEX_TOKEN` set on the container decides who can sign in. Without it, or if plex.tv refuses it, sign-in fails with 409. Restore `secret.key` or set `PLEX_TOKEN` and restart, or start with an empty config folder.
- Before a server is linked and without a working token, any account that owns a Plex server can sign in and claim the instance. An account that owns none gets 403.
- If plex.tv can't be reached or answers with something that isn't a resources list, sign-in fails with 503.

The `/api/auth/sso` routes are [single sign-on](../guides/single-sign-on.md). `settings` and `connect` need the owner's browser sign-in and refuse the API token. Saving and connecting also refuse a sign-in made through single sign-on. The client secret is never returned, only `has_secret`.

`/servers` is the Plex server picker. It lists shared servers too, which the wizard won't let you select. `/link` checks with plex.tv that `machine_id` is a server the caller's account owns (403 otherwise). Each server from `/servers` has `linked`, true for the one Shortlist uses now.

`/replace` connects a replacement for the linked server. It needs the owner's browser sign-in and refuses the API token. It returns `{dry_run, libraries_missing[], rows_switched_off[], rows_off, people_without_access[]}`. `dry_run` is true unless you send `false`, and a dry run changes nothing. It answers 403 when the account doesn't own the new server, 409 when nothing is linked, the server is the linked one, the old server still answers with Shortlist's rows, the address answers as another server or a run or job is in progress, 422 when the address is blocked, 502 when plex.tv or the new server can't be read, and 500 when the backup fails.

## Users

```
GET    /api/users
GET    /api/users/{id}/avatar
PATCH  /api/users/{id} {enabled?, manage_sharing?, nickname?, request_tag?, requested_by_tag?, shown_name?, seerr_user_id?, prefs?}
DELETE /api/users/{id}
POST   /api/users/sync
POST   /api/users/set-enabled {enabled}
```

- `seerr_user_id` (integer 0 or more, default 0 = automatic, by the Overseerr account's Plex sign-in) is the Overseerr user a "Your requests" row reads this person's requests from. An account can belong to one person (409 naming the holder, unless that person has left the server or been removed). `GET /api/settings/overseerr/options` lists each account with its `plex_id`. Choosing an account (any nonzero value, including the one already chosen) reads Overseerr first and returns 409 when Overseerr is not connected, 502 when it cannot be reached (nothing is saved), and 400 when it has no such account.
- `requested_by_tag` (string, max 64, default "") is a Radarr/Sonarr tag a "Your requests" row credits to this person when it fits no row's tag pattern. "" clears it. A tag two people both claim credits neither, and so does one whose leading number is the Overseerr user ID of an account chosen for someone else.
- `nickname` (string, max 255) is what Shortlist calls this person on your screens. `{user}` in a row name
  uses it only when they have no `shown_name` and `row.user_name` is `shortlist`. `""` goes back to
  their Tautulli or Plex name. A name that would give two people the same row title is refused.
- `shown_name` (string, max 60, one line) is the name they see on rows and in emails, over `row.user_name` and
  `email.user_name`. `""` clears it. Each user in a response has `called: {screens, rows, emails}`, each
  `{name, source, order}`, `order` being the sources in use there. See
  [what people are called](../guides/people-and-sharing.md#what-people-are-called).
- A `prefs` key sent as `null` clears that preference. Omitted keys keep their stored value.
- `GET /api/users/{id}/avatar` answers 200 with this person's Plex profile picture (WebP, at most 96x96), or 204 with no body when they have none of their own, are unknown or were removed.
- `DELETE` only works for someone plex.tv no longer lists (409 for anyone still on the share). It drops their picks and run history and hides them from the list. Their user record and saved share-filter snapshot stay, for uninstall.
- `PATCH` with `enabled: true` returns 409 for someone who has left the server or been removed. Switching them off still works.
- `sync` pulls shared and Home users from plex.tv, plus the server owner, whom that list never returns. It answers `{added, updated, total, queued}`, 502 with the reason when the read fails, and 409 when Plex is not connected.
- `set-enabled` enables or disables every user at once. It answers `{updated, cleaned, enabled, queued}`.
- `queued` is true while the change is still waiting, because a run holds Plex or Plex could not be reached. For `sync` the counts are then zero. `PATCH` answers with the person plus `queued`.

`manage_sharing` (default true) is separate from `enabled`. `enabled` decides whether someone gets a row.
`manage_sharing` decides whether Shortlist may edit that account's Plex share filters. When it is false,
Shortlist adds no exclusions for that account and removes the ones it added. Every
other account still hides that person's row. Changing it rewrites the filters immediately.
`enabled=false` still writes the account's filters unless `manage_sharing` is also false, and then nothing is
written. The exclusion for a restricted shared row is not removed, and later changes to that row's audience
don't reach an account that is left alone. Switching management back on resyncs it. See
[Leaving someone's Plex sharing alone](../guides/people-and-sharing.md#leaving-someones-plex-sharing-alone).

```
GET /api/users/{id}/rows
PUT /api/users/{id}/rows/{collection_id} {muted?, row_size?, recent_count?, favourite_count?, older_count?}
```

`recent_count` (1-25) overrides how many recent watches the `llm_web` source searches for this person on this row. `favourite_count` and `older_count` (0-10) override how many long-time favourites and older watches it also draws on. Null clears a field back to the row's own setting. The GET returns effective counts and the person's `override` values.

- `GET /api/users/{id}/history-mix?collection_id=&section_key=` -> `{recent, favourites, older: [{title, year, media_type, tmdb_id}], favourite_count, older_count}`. The watches that person's AI web search draws on this week, for that row. With `section_key`, the titles that library's copy of the row draws on. Read live from Plex. 404 for an unknown person or row, 502 with a redacted message if Plex can't be read.
- `GET /api/users/{id}/runs?limit=` (1-50, default 15): this person's outcome per run, with `status`, `reason` for a non-failing skip, `duration_ms`, their diff and picks.
- `GET /api/users/{id}/runs/summary` -> `{included, total}`.
- `GET /api/users/{id}/outcomes` -> `[{tmdb_id, media_type, title, row, outcome, percent, watched_at, finished_at}]`. What became of each pick. `outcome` is `finished|dropped|bounced|watching`.
- `GET /api/users/{id}/history?limit=` (1-100, default 25): recent watches read live from Plex. Each item has `title`, `tmdb_id` (null when Plex knows none), `media_type`, `watched_at` and `year`. 502 if it cannot be read in full.
- `GET /api/users/search/titles?q=&media_type=movie|show` -> `[{tmdb_id, title, media_type, year}]`. TMDB's matches.
- `POST /api/users/{id}/blocked-seeds {tmdb_id, title?, media_type?, year?}` and `DELETE /api/users/{id}/blocked-seeds/{tmdb_id}?media_type=movie|show` -> `{blocked_seeds: [{tmdb_id, title, media_type, year}]}`. A movie and a show can share a `tmdb_id`, so send `media_type` (`movie` or `show`) to act on one of them; without it a block or unblock covers both. Blocked titles stop shaping this person's picks. The watch stays in their history.

`GET /api/users/{id}/watched?q=&media_type=movie|show&library=&limit=&offset=` (`limit` 1-200, default 25) -> `{items, total, libraries, last_full_sync_at, synced_titles, dislike_threshold, ratings_trusted, rated_count}`. It searches the person's whole cached watched set, which recommendations are filtered against, without reading Plex.

- Each item carries `watch_count`, `viewed_leaf_count` and `leaf_count` (null for movies, for "3 of 8 episodes"), and `user_rating` (what this person rated it in Plex, 0-10, or null).
- One item per title. A title in several Plex libraries is cached once per library and the copies merge, with `libraries` naming them (empty until that person's next sync records it). The merge takes the newest watch date, the summed play count, the furthest progress, and the lowest whole-number rating (a fractional one only when no copy has a whole number).
- `total` counts titles and `synced_titles` counts stored library copies.
- `library` filters to titles held in that library, by Plex display name. Results still name every library they live in. The top-level `libraries` is a list of `{name, media_type}` for every library this person has a watch in, and the filter never narrows it.
- `last_full_sync_at` is null while any library has never had a full read, which means the set is incomplete.
- `dislike_threshold` is the rating cutoff in force (null when `recommendations.use_plex_ratings` is off). `ratings_trusted` is false when this account's ratings look tool-written, and then none are used. `rated_count` counts the whole set, not the page.

<span id="watching-account-the-owners-escape-from-seeing-everyones-rows"></span>

## Watching account

- `GET /api/watching-account/candidates` -> `[{plex_account_id, title, protected, already_a_shortlist_user}]`. Plex Home users the owner could move their watching to. The admin account is never one. `already_a_shortlist_user` means the account has a row of its own.
- `GET /api/watching-account/snapshots` -> `[{id, user_id, username, taken_at, entries, complete}]`. Transfers that can still be undone, newest first, without snapshots an undo took. `complete: false` means a library was unreadable when it was taken, so restoring could remove watches it never recorded.

`POST /api/watching-account/transfer {to_user_id, from_user_id?, dry_run?}` -> `{planned, applied, unreachable, failed, marks, unmarks, offsets_set, offsets_cleared, removals_preview, verify_mismatched, verify_checked, shows_cleared, target_unreadable, events_copied, titles_cached, snapshot_id, dry_run, source_empty, errors}`. It replicates one account's watch state onto the watching account: the exact episodes, rewatch counts and position in anything part-watched.

- The target is refused with `400` unless it is one of your own Plex Home users, still in your Plex Home, and without a row of its own.
- `from_user_id` defaults to the owner. Name another account when the history to copy lives on one you already moved to. It is read with that account's own server token, never the admin's, so one person's history can't be copied under another's name.
- The copy mirrors the source. `unmarks` and `offsets_cleared` count what it removes from the target because the source hasn't watched it. Dry-run first: `removals_preview` names up to 50 of them.
- A snapshot of the target is taken before the first write. `snapshot_id` is what `/undo` needs.
- `unreachable` counts titles in libraries that account can't see (PMS 404). Normal. `failed` counts writes that raised (a timeout, a 500) and still hadn't landed after the account was read again and they were retried once. `errors` then starts with a sentence to show the owner.
- `verify_mismatched` comes from re-reading the target afterwards, so it shows what landed.
- If writes failed because Plex didn't answer, the call answers `502` and the job is tried again. A copy or undo stops early after five writes in a row that Plex does not answer.
- `source_empty` means the source has nothing watched, and nothing is written. `planned: 0` means the two already match.
- `shows_cleared` counts show rows un-scrobbled because every episode was removed. `target_unreadable` lists libraries the target can't see. That isn't a failure, but it makes the snapshot partial, so undo is refused for it.

`POST /api/watching-account/undo {snapshot_id, dry_run?}` returns the shape of `/transfer`. It restores the watching account exactly as the transfer found it, counts and positions included. A second undo of the same snapshot is refused. Undo mirrors too, so it removes anything watched on that account since the copy: dry-run it and read `removals_preview`. It takes its own snapshot, so an undo is itself undoable.

While a run is changing Plex, both calls answer `503`. A real copy or undo answers `{detail, queued: true}`: it is queued and finishes on its own. A dry run answers `{detail}`: send it again later.

## Privacy status

```
GET /api/privacy/status -> {read_at, summary, accounts[], rows_on_plex, rows_error, error, enforcement, snapshots_kept}
```

Shown at `/privacy`. It reports what can be verified about row hiding right now for an ordinary shared account, with three live reads:

- each exclude sits in the filter where Plex applies it (an exclude stored behind a `|` is ignored by Plex)
- the rows exist on the PMS now
- Plex was applying the excludes on Home for the accounts a run spot-checked (naming the run and when)

For accounts with a Restriction Profile, `enforcement.unhideable` lists who a run saw other people's rows for, and `enforcement.unchecked` lists who that run could not look through. `unchecked` is null when the run did not record it.

It claims nothing outside Home, for a parental-profile account or for the owner. Every cell is a live read or "not checked".

`snapshots_kept` counts the saved pre-Shortlist sharing settings uninstall reads. It is reported even when plex.tv can't be read.

Verdicts rank: unreadable > rows_unknown > missing > filter_unreadable > not_enforced > unhideable > clean. The next run fixes `missing`. `filter_unreadable` (account state `unreadable_filter`) is a filter Plex itself fails on, a label with a raw `&`. It stays until you rename the label.

## Rows

```
GET/POST      /api/collections
PATCH/DELETE  /api/collections/{id}
PATCH         /api/collections/{id} {dry_run: true}
DELETE        /api/collections/{id}?dry_run=true
DELETE        /api/collections/{id}?only_if_off=true   # 409 for a row that is switched on
GET           /api/collections/wizard-facts
```

`GET /api/collections/wizard-facts` -> `{people, home_people, films, shows, watched_by_two, watched_by_three, watchlists, next_season: {name, emoji, starts, day}, ai}`, what "Choose your rows" suggests rows from. `people` counts who gets rows and `home_people` those of them in your Plex Home. `watched_by_two` and `watched_by_three` are titles watched by at least that many of them in the last 30 days. `watchlists` counts those with a title on their Plex Watchlist. `films`, `shows`, `watched_by_two`, `watched_by_three`, `watchlists` and `next_season` can be null when they can't be told.

`dry_run` previews what an edit would do to Plex. Narrowing a row's media or libraries deletes its collections in the libraries it no longer covers. The response carries the projected plan plus `preview_incomplete`, set when the libraries couldn't be read, so what gets removed is unknown. A real edit made while they can't be read is saved, and the removal is queued until Plex answers. POST rejects `dry_run` with 422.

A field the row body does not declare is refused with 422, inside `poster` and `hub_anchor` too. PATCH validates the merged row, so a refused combination can't be reached one field at a time.

### Row fields

Basics:

- `name` (required, max 255) and `name_template`: the row's name, and the title written on Plex.
- `enabled` (default true), `media` (`movie`, `show` or `both`, the default), `build` (`per_person`, the default, or
  `shared`) and `audience` (`everyone`, the default, or `subset`).
- `schedule` (five-field cron, default `30 3 * * *`): when the row runs. `""` means it never runs on a schedule.
  A date no year has, such as 31 February, is refused with 422.
- `watched_pct` (0-1), `refresh_days` (0-365), `idle_hold_days` (0-365) and `recent_count` (1-25) override the
  [settings](settings.md#rows-and-recommendations) of the same name; null inherits.
- The `req_*` fields are the [per-row request overrides](settings.md#per-row-request-overrides).

Selection:

- `request_tag`, `candidate_sources`, `library_keys`. `candidate_sources` takes `ai_similar` (AI names similar titles). `just_finished` is only for a "Because you just finished" row, which is one per person and can add only `ai_similar`.
- `size` (5-40, or 5-200 with `requests_row` or `watchlist_row`; default 15): how many titles the row holds in each library.
- `audience_user_ids`: the people (`id` from `GET /api/users`) a row with `audience: "subset"` is for.
- `min_watchers` (int, 2 or more, default 2): on a shared row, how many different people in its audience must have watched a title before that watch can shape the row.
- `max_seeds`: how many watched titles the row is built from (1-100; null inherits `recommendations.max_seeds`).
- `max_runtime`: longest title in minutes (1-600; a film's runtime, a show's episode runtime).
- `min_year` and `max_year`: release-year range (1850-2200, either end optional). `min_year` later than `max_year` is refused with 422, and a PATCH is checked against the stored other end too. A show's year is its first-air year.
- `min_rating`: lowest TMDB rating (0-10; 0 is no limit).
- All four limits above are null (no limit) by default, and PATCH null clears one. A title whose value TMDB doesn't know (or whose lookup failed) is kept. A title TMDB has no votes for is dropped once `min_rating` is above 0. Changing one rebuilds the row on its next run. They apply to watch-again rows and newcomer fallback picks. Request demand follows year and rating, not runtime. The editor offers them on picked, because-you-watched and watch-again rows only.
- `favourite_count` and `older_count`: how many long-time favourites and older watches the row's AI web search draws on besides the recent ones (0-10 each; null inherits `recommendations.favourite_count` and `recommendations.older_count`).
- `recency`: how much a title's release date counts when ranking it for this row (-1.0 to 1.0: negative leans older, 0 ignores age, positive leans newer; null inherits `recommendations.recency`).
- `cold_start`: what the row does for someone below `recommendations.min_history` (`popular` or `skip`; null inherits `recommendations.cold_start`).
- `fallback_name`: what to call this row for someone whose name can't be filled in, such as a `{top_seed}` row for a person with nothing watched. `""` (the default) means the row is not built for them. A value containing `{top_seed}` is refused.
- `seed_window`: how many recent watches a one-title row cycles between, one per day (1-20, default 1 = always their most recent; no global to inherit).
- `sorted_by`: who sorts the delivered row (default `shortlist`). `plex` makes it a Plex smart collection that Plex sorts, and needs `pick_order` of `rating`, `newest` or `shuffle`; any other pairing is a 422. A requests row takes only `shortlist`; `plex` is a 422 for it. A watchlist or trailer row reads `pick_order` only with `plex`, and a trailer row then takes only `shuffle`.
- `hide_watched`: Plex hides from each person the titles they have finished (default `false`). Needs `sorted_by` of `plex`, with `rewatch` and `trailer_row` off; any other pairing is a 422.
- `triggers`: `[{event, genres, genre_rule, libraries, any_library, in_row}]`, default `[]`. Refreshes the row soon after someone in its audience finishes something (`finished_film`, `finished_episode`, `finished_season`, `finished_show`). `genre_rule` is `only` (default) or `except`. An empty `libraries` is the row's own libraries; `any_library: true` counts every library. `in_row: true` counts only titles that were in the row. The refresh changes only the titles, order and name of rows that already exist.
- `trigger_gap_minutes`: least time between those refreshes. `null` is 10 (per person), 60 (shared) or 720 (AI row with a new list on a schedule). Under 60 on a shared row is a 422.
- `GET /api/collections/{id}/refreshes` -> `{refreshes: [{id, user_id, person, event, title, year, status, reason, added, removed, changed, at, due_at, run_id}]}`, newest 20. `status` is `waiting`, `running`, `done`, `unchanged` or `skipped`. `changed` is the larger of `added` and `removed`; `due_at` is set while waiting; `run_id` is the run that did it, or null.
- `GET /api/runs` leaves those refreshes out; `?watch=true` includes them.
- `popular_days`: on a shared row, count only what people watched in the last `30` or `90` days (null, the default, counts all time).
- `pick_order`: how the delivered collection is ordered (default `best`). Values are `best`, `rating`, `newest`, `shuffle`, `new_first` (titles that arrived this run lead) and `rotate` (the front advances by one title a day).

Schedule and seasons:

- `show_days`: which days the row appears, as ISO weekdays 1=Mon to 7=Sun (`[]` = every day; values outside 1-7 are refused; stored sorted and de-duplicated).
- `seasons`: the seasons a seasonal row follows. Use the built-ins `valentines`, `halloween`, `christmas`, or the slug of one of your own seasons (see `/api/seasons`). `[]` means not seasonal. Stored de-duplicated in calendar order, and unknown slugs are refused.
- `season_lead_days` (0-90, default 30) and `season_after_days` (0-30, default 0): how many days before and after each built-in season's day the row shows. Your own seasons carry their own timing.
- A name using `{season}` or `{season_emoji}` is refused on a row with no seasons.

Read-only in responses:

- `slug`, and for an AI row `theme_name` and `theme_emoji`.
- `last_delivered_at`: when the row last delivered, null until it has.
- `on_plex`: whether the row has a collection on the server now. False after it is switched off, until it next builds.
- `preview_titles` (list response): up to four `{rating_key, title}` from the row's latest real delivery, best rank first. `[]` for a row never built.
- `shown_today`: resolved on the server's clock (false outside a seasonal row's seasons).
- `season_status`: `{showing, next}`, each `{slug, name, emoji, starts, ends}` or null. Null for a row with no seasons.

Placement and artwork:

- `placement` and `placement_friends` (default `both`): where the owner's own collection and everyone else's show: `both`, `home`, `library` or `off` (see [Placement](settings.md#placement)).
- `sort_order` (int, default 0): the row's place in your Rows order, lowest first. Ties go to the older row.
- `hub_anchor`: per-row shelf-placement override.
- `poster`: custom row artwork `{mode: ""|upload|text|ai, title, subtitle, style}`. `generate` is accepted as an older name for `ai`.

Behaviour:

- `defer_rename` (bool, default false; used on PATCH): saves a new `name_template` without renaming the row's collections on Plex. Call `POST /api/collections/{id}/rename` to rename them.
- `requests_early_refresh` (bool, default true; "Your requests" rows only): rebuilds the row soon after one of its requests arrives on Plex.
- `rewatch` (bool, default false) makes a rewatch row: already-finished titles come first and unwatched ones only fill what is left. Finished titles come from the person's own history in that library: favourites by Plex rating, then titles close to their current taste, then longest unseen.
- `rewatch_cooldown_days` (int 0-365, default 30) leaves out anything finished within that many days, on a rewatch row only. 0 disables it.
- `unstarted_only` (bool, default false; accepted on any row that can hold shows) drops every series the person has started, however little. It only matters when `watched_pct` is above 0, since 0 already excludes started series (see [What "already watched" means for a show](concepts.md#what-already-watched-means-for-a-show)).
- Two combinations are refused (422): `rewatch` with `unstarted_only`, and `unstarted_only` on a `media: "movie"` row.
- `requests_row` (bool, default false) makes a "Your requests" row: the titles this person asked for in Overseerr, or that carry their requester tag in Radarr or Sonarr, that are on Plex and unwatched, newest arrival first, with no candidates, curation or padding. Sources are whichever of Overseerr, Radarr and Sonarr have a URL and key in Settings → Connections, whatever `requests.*` says. Refused (422) with `build: "shared"`, `rewatch` or `seasons`. A person with nothing ready in a library has that collection removed, and only on a run where every source was read in full.
- `watchlist_row` (bool, default false) makes a "From your watchlist" row: the titles on this person's own Plex watchlist that are in the library and unwatched, in watchlist order unless `sorted_by` is `plex`. Plex shows your own list and your friends'; Overseerr, if connected, covers others who have signed in to it. Refused (422) with `build: "shared"`, `rewatch`, `seasons`, `requests_row` or a theme. The idle hold does not apply to it. A person with nothing to show in a library has that collection removed, and only on a run where that person's watchlist was read in full.
- `trailer_row` (bool, default false) makes a [**Titles to ask for** row](../guides/requests.md#show-them-in-plex). Refused (422) with `build: "shared"`, `media` other than `both`, `library_keys`, `rewatch`, `seasons`, `requests_row`, `watchlist_row` or a theme. It can't be changed after the row is created. Its titles keep to the row's `min_year`, `max_year` and `min_rating`, `max_runtime` is ignored, and `agent_prompt` says what the AI looks for. `titles_from` (`rows`, `ai` or `both`, default `rows`) says [where its titles come from](../guides/requests.md#let-ai-find-the-titles); anything but `rows` is refused (422) on another kind of row.
- `requests_window_days` (int 0-3650, default 90) drops titles that arrived more than that many days ago. 0 keeps every title until watched.
- `requests_tag_pattern` (string, max 128, default "") credits Radarr/Sonarr tags matching the pattern to the person it renders for. It must contain `{username}` (their Plex username) or `{name}` (their Shortlist display name). Matching is case-insensitive with spaces read as dashes. Overseerr's own `<user id>-<username>` tags are read regardless, and a tag two people render to credits neither.
- `description` (string, max 2000, default "") is the collection's Plex summary, filled per collection with `{user}`, `{library_name}` and `{top_seed}`.
- `sort_title_prefix` (string, max 64, default "") makes the collection's Plex sort title the prefix plus the row's current name. It orders the library's Collections tab, not Home. "" on either field leaves it on Plex alone, and whitespace alone is stored as "". Both reach Plex on the row's next run, written locked, replacing the field's value. Clearing one (or a `{top_seed}` description rendering empty) blanks and unlocks the field, only while Plex still holds exactly what Shortlist wrote, so a value set since by a person or another tool is never wiped. The field's earlier value is not restored.
- Title clashes: a row's title (its `name_template`, else `name`, and its `fallback_name`) must not match another row of the same build that could build in one library with it. A clash is refused with 422 naming that row. Rows whose `media` types never meet, or whose `library_keys` are both set with no key in common, may share a title. An empty `library_keys` means every library of its type, including ones added later. PATCH re-checks when `media`, `library_keys` or `build` change, and refuses only a clash the row did not already have.

`GET /api/collections/{id}/effectiveness` -> `{delivered, watched, finished, first_delivered_at, matured_days, matured, per_library}`. `matured` is null until picks are old enough to judge, so a newer row reads as "too early". A pick counts only if watched while the row was still showing it.

### Other row endpoints

```
POST /api/collections {ai_instructions: {mode, text}}
PATCH /api/collections/{id} {ai_instructions: {mode, text}}
POST /api/ai/web-prompt-preview {ai_instructions?, server_text?, recency?, favourite_count?, older_count?, max_seeds?}
GET  /api/picks/{rating_key}/poster
POST /api/collections/{id}/rename {name_template?, old_template?, dry_run?}
POST /api/collections/{id}/cleanup {dry_run?}
POST /api/collections/{id}/poster/upload
GET/DELETE /api/collections/{id}/poster/image
POST /api/collections/{id}/poster/preview {title, subtitle, style}
```

- `ai_instructions.mode` is `default`, `add` or `own`: per-row instructions for AI web search. `default` follows the server-wide `llm_web.instructions` setting, `add` appends the row's text after it, `own` uses only the row's text. `text` is up to 2000 characters. `add` or `own` with no text is rejected with 422 "Write the AI instructions, or choose Use the default."
- `web-prompt-preview` -> `{backend, system, builtin_guidance, builtin_template, inert, wide}`. What AI web search would be told, without searching or saving anything (owner only). With the AI's own search, the release years asked for follow `recency` (the row's Recent releases; the server setting when omitted). `builtin_template` is `builtin_guidance` with `{count}`, `{year}` and `{last_year}` left unfilled. `inert` is true when the instructions would have no effect: no AI provider is configured, or the backend is native and the provider can't search the web. `favourite_count`, `older_count` and `max_seeds` default to the server settings. `wide` is true when such a row also sends the person's favourites and older watches, and `system` and `builtin_guidance` then speak of their viewing history.
- `picks/{rating_key}/poster` returns image bytes: a pick's artwork, proxied from the PMS. Owner only. It refuses any thumb path that is not on this server.
- `rename` -> `text/event-stream`. Renames this row's collections on Plex: one `rename` event per person, then a `done` event. `old_template` is the title the row rendered as before, which tells this row's collection apart from the person's other rows. `dry_run` previews and writes nothing. While a run or another change is writing to Plex, the new name is saved, the rename is queued to follow it, and the stream is a single event with `queued: true` and the reason in `error`, with no `done` event.
- `cleanup` removes this row's Plex collections for everyone. `dry_run` previews.
- `poster/upload` takes a multipart image. `GET poster/image` serves what the row's saved poster mode gives: the uploaded image for `upload`; for `text`, `ai` and `generate`, the rendered preview (a text poster is rendered on demand, an AI one is never generated here); 404 for Plex's own poster or when there is nothing to serve. `DELETE poster/image` removes the uploaded artwork. `poster/preview` returns a generated sample image. 422 for a text poster whose title the font can't draw.

### Seasons

```
GET    /api/seasons
GET    /api/seasons/presets
POST   /api/seasons
PUT    /api/seasons/{slug}
PUT    /api/seasons/{slug}/name
DELETE /api/seasons/{slug}
POST   /api/seasons/preview
POST   /api/seasons/next-date
GET    /api/seasons/tmdb-tags?q=&media=movie|show
GET    /api/seasons/plex-collections?q=
GET    /api/seasons/library-search?q=
```

`GET /api/seasons` -> `[{slug, name, emoji, description, builtin, original_name, rule, rule_label, next_dates, next_windows, today, lead_days, after_days, preset, tags, genre, excluded_genres, collections, picks, used_by}]`. Every season in calendar order (owner only).

- `rule` is `{kind: fixed|nth|easter|month, month, day, nth, weekday, offset}`. `rule_label` is it in words ("4th Thursday of November"). `next_dates` is the next two dates it falls on. `today` is the server's date, which those dates are counted from.
- Built-ins have empty sources and null `lead_days` and `after_days` (the row's apply). `used_by` lists the rows that tick the season.
- `original_name` is a renamed built-in's own `{name, emoji}`, in the language set in `row.language`, and null for every other season.
- For `month`, `next_dates` anchors each showing on its last day and `next_windows` gives the two exact `{start, end}` calendar-month spans, including leap days. Other rules return `next_windows: []`.

`GET /api/seasons/presets` -> `[{key, label, category, description, preset, name, emoji, rule, lead_days, after_days, tags, genre, excluded_genres, collections, picks, note}]`: the ready-made seasons not yet added. `category` is `holidays`, `film_days` or `spotlights`. `label` carries the region ("Thanksgiving (US)"), `name` does not. `name` is in the language set in `row.language`; `label` is always English.

`POST /api/seasons` takes a season body (`name`, `emoji`, `rule`, `lead_days`, `after_days`, `tags`, `genre`, `excluded_genres`, `collections`, `picks`, optional `preset`) and returns 201 with the season. A `month` rule shows for the whole selected month, and its stored `lead_days` and `after_days` are zero. It does not add the season to any row.

`PUT` and `DELETE` on `/api/seasons/{slug}`:

- PUT -> season. DELETE -> 204. The slug never changes on PUT.
- Refused with 422 and a plain-English `detail`: a bad date rule (29 Feb included), no tag, collection or film, a name another season already has (case-insensitive, built-ins included), or a name and emoji that would title a row named after its season (`{season}`) like another row it can share a library with (the detail names the rows).
- Built-ins return 403 on PUT and DELETE. Rename one with `/name`.
- DELETE unticks the season in every row, and returns 409 naming the rows when it is a row's only season.
- A PUT that moves the season's dates, or a DELETE, re-applies today's visibility to the rows whose answer for today changes.

`PUT /api/seasons/{slug}/name` takes `{name, emoji}` and renames a built-in season, returning it. Rows show the new name from their next run. Send the `name` and `emoji` inside `original_name` to restore it. 422 for a name another season has, or a name and emoji that would title a row like another row, as above; 409 for one of your own seasons, which `PUT /api/seasons/{slug}` renames.

`POST /api/seasons/preview` takes a draft season body, plus the row's `media` (`movie`, `show` or `both`, default `both`) and `library_keys` (default every library). It returns `{next_date, rule_error, total, movies, shows, from_tags, from_genre, from_collections, from_picks, per_tag, per_collection, sample}`.

- How many of the draft's titles the row can draw, of its media type, in its libraries, split by source, plus up to 10 titles in `sample`.
- `movies` and `shows` split `total` by type, and are null for a type the row builds in no library of.
- An invalid rule returns 200 with `rule_error` set. 503 without a TMDB key or before Plex is connected, 502 when either fails.
- Counts precede row filters and shared-row watcher thresholds, so they don't promise a full delivered row.

`POST /api/seasons/next-date` takes a date rule (`kind` `fixed`, `nth`, `easter` or `month`; `month`; `day`; `nth` 1-4, or -1 for the last; `weekday` Monday=0; `offset`) and returns `{next_date, next_windows, rule_error}`. Owner only.

- `next_date` is when the rule next falls, as an ISO date on the server's clock. It calls neither Plex nor TMDB.
- An invalid rule returns 200 with `next_date` null and `rule_error` set.
- For `month`, `next_date` is the month's last day and `next_windows` supplies the next two complete `{start, end}` spans. Other rules return `[]`.

The three search endpoints look up TMDB keywords, the PMS's collections (read only; each with its library's `media_type`), and the libraries' titles. A `q` under 2 characters returns `[]` without asking anyone. Each tag carries `movies` (how many films TMDB tags with it) or, with `media=show`, `shows` instead. The other count is null.

### AI rows and themes

```
GET  /api/themes/capabilities
GET  /api/themes/prompts
POST /api/themes/preview {brief?, change?, media?, current_theme_id?, current_draft?, collection_id?, guidance?}
POST /api/themes {draft, tokens?, collection_id?, stats?}
PUT  /api/themes/{id}
GET  /api/themes/{id}
POST /api/collections/{id}/ai-pause {paused}
GET  /api/collections/{id}/theme-rotation
PUT  /api/collections/{id}/up-next {user_id, theme_id}
POST /api/collections/{id}/up-next/regenerate {user_id}
```

- `capabilities` -> `{ai: bool}`. Whether there is an AI to ask: a provider, or a connected [AI plan](#ai-plans) in use.
- `prompts` -> `{guidance, mechanics}`. What the AI is told when it writes a theme: the editable guidance and the locked mechanics.
- `preview` -> `{draft, stats: {named, resolved, in_library, after_rules}, diff, tokens}`. It saves nothing. It asks the AI to write a theme from `brief` (required), or to refine one by `change` (required): a saved theme (`current_theme_id`) or an unsaved draft (`current_draft`). `media` is `movie`, `show` or `both` (default). A paused row is refused with 409. `guidance` is up to 4000 characters, and empty keeps Shortlist's.
- The AI names each title as a movie or a show, and only that kind is looked up. A title with no kind is left out. Every title is checked against TMDB and the library, and the limits apply to the titles your libraries hold (an AI row never requests a missing one).
- A refinement keeps the stored description (it goes to the AI as context and comes back unchanged in `draft.brief`) and the theme's tags and genres, hand-added ones included, unless the AI says to drop them.
- Genres only match films. A theme that covers shows alone is written without any, and a save whose only content is genres is refused for one.
- `diff` is null for a new theme. Otherwise it lists added and removed titles, tags and genres with before and after title counts.
- `POST /api/themes` returns the theme. It stores `name`, `emoji`, `brief`, `origin` (`ai` or `manual`), `media`, `tags`, `genres`, `excluded_genres`, `collections`, `picks` (up to 200) and `rules`. PUT takes the same body. `tokens` is what the AI call cost (0 for a hand edit), added to the theme's and the row's totals.
- `ai-pause` returns the row. A paused row keeps its theme and keeps building from it, and the theme endpoints answer 409 until resumed. 422 for a non-AI row.
- AI row fields: `theme_id` (the stored theme, null for other rows), `ai_paused`, `ai_tokens` (tokens spent on this row).
- Explore and over-time fields apply to AI rows (422 on other rows), with two exceptions: `avoid_rows` is also taken by any per-person row that isn't a requests, watchlist, Titles to ask for or watch-again row, and `min_titles` by a Titles to ask for row. Clearing `theme_id`, or changing a row's kind, resets what the row can no longer have:
  `theme_mode` (`"fixed"` default, or `"explore"`), `explore_brief` (up to 500 characters, default `""`),
  `theme_days` (1-90, null for 7), `min_titles` (2-40; on Explore and Titles to ask for rows, the row is not shown in a library where fewer titles fit; null is off), `refresh_share` (share of picks swapped on a refresh, above 0 and up to 1; null keeps two thirds, so a third is swapped),
  `repeat_cooldown_days` (1-365; null is off), `avoid_rows` (slugs of other per-person rows to keep out; null is none).
- `theme-rotation` -> `{mode, days, targets: [{user_id, name, muted, current, next, started_at, next_due_at, history}]}`. Where each person's Explore rotation stands. `current` and `next` are `{theme_id, name, emoji, started_at}` or null. `next_due_at` is when the current theme ends and the next one starts. `history` is their last six earlier themes, newest first. `muted` is true for someone who muted the row: no theme is written for them, and `up-next` and `up-next/regenerate` refuse them with a 422. 404 for a row that is not an AI row.
- `up-next` returns a theme ref. It points a person's Up next at a saved theme, replacing any queued, and changes nothing on Plex. 422 unless the row is on Explore.
- `up-next/regenerate` returns a theme ref. It writes a new Up next theme for one person now, with one AI call. 409 while the row's AI is paused, 422 without an AI provider or when the row is not on Explore.

## AI rows with a new list on a schedule

```http
GET    /api/agent-rows/status
GET    /api/agent-rows/instructions?scope=&size=&ask_missing=
POST   /api/agent-rows/try {collection_id?, prompt, scope?, tools?, max_steps?, max_tokens?, max_searches?, history?, ask_missing?, watched_pct?, media?, library_keys?, user_id?, size?, max_runtime?, min_year?, max_year?, min_rating?, recency?}
GET    /api/agent-rows/runs/{run_id}
GET    /api/collections/{id}/agent-runs?user_id=
POST   /api/collections/{id}/agent-runs {user_id?}
POST   /api/collections/{id}/agent-changes {text}
DELETE /api/collections/{id}/agent-changes?added_at=
```

- A row is one of these when `theme_mode` is `"agent"`. It takes `agent_prompt` (10 to 2000 characters), `agent_scope` (`"everyone"` with `build: "shared"`, or `"person"` with `build: "per_person"`), `agent_tools` (`"trending"`, `"web"`, `"popular"`, `"similar"`, and `"watchlist"` with scope `"person"`), `agent_history` (10-200, default 50), `agent_ask_missing` (default false), `agent_max_searches` (1-20, default 6), `agent_max_steps` (4-30, default 10), `agent_max_tokens` (20000-500000, default 150000) and `theme_days` (null for 7). `theme_id` is set by Shortlist, so leave it out. `agent_changes` is read-only there. Seasons, rewatch, requests and watchlist rows are refused.
- `status` -> `{ai_ready, web_search_available, trending_available, library_indexed, popular_available, requests_on}`. `ai_ready` means there is an AI to ask: a provider, or a connected [AI plan](#ai-plans) in use.
- `instructions` -> `{text}`: what the AI is told before the request. `scope`, `size` and `ask_missing` choose which version.
- `try` -> 202 `{run_id}`. `scope` `"person"` needs `user_id`. It saves only the run. With `collection_id` (a saved row), its tokens are added to that row's count. `size` is the row's size (null is the server's). `min_rating` is the lowest TMDB rating (0 to 10). `recency` is -1 (older) to 1 (newer); null is the server's. 409 while another try is running.
- `agent-runs` (POST) -> 202 `{run_ids}`, one per list being made; the row is then built for whoever got one. People whose list is already being made are skipped; 409 when that is everyone, or while everyone is paused.
- A run is `{id, collection_id, user_id, person, status, cause, name, idea, picks: [{tmdb_id, media, title, year, reason}], missing: [{tmdb_id, media, title, year, reason}], steps: [{tool, asked, found, held, order, seen, names, terms, rating_keys}], tokens, error, started_at, finished_at}`. In a step, `names` are the first 40 titles or pages found, `rating_keys` the Plex keys of the first 6 titles, `terms` (up to 12, then `and N more`) what was asked in its parts, and `seen` how many titles it could choose from by then. Poll while `status` is `running`. It ends `ok`, `failed` or `capped`, and `error` says why. `cause` is `schedule`, `try`, `event` or `owner`.
- `agent-runs` (GET) -> `{runs}`, the newest 30, newest first; `user_id` narrows it to one person. The newest 10 runs of each row and person are kept, plus the last good one.
- `agent-changes` -> `{changes: [{text, added_at}]}`, oldest first, the newest 10. `text` is up to 300 characters.

## AI plans

```http
GET    /api/plans
POST   /api/plans/{plan_id}/sign-in
GET    /api/plans/sign-in
POST   /api/plans/sign-in/code {code}
DELETE /api/plans/sign-in
PUT    /api/plans/current {model?, use?}
GET    /api/plans/current/models
POST   /api/plans/current/test
POST   /api/plans/current/sign-out
```

These need the owner's browser session. `plan_id` is `codex` (ChatGPT), `chatgpt` (ChatGPT without its program), `claude` or `copilot`.

- `GET /api/plans` -> `{choices: [{id, title, available, download_mb, pastes_code, other_way_to}], plan, sign_in}`. `available` is false when the company has no program for this kind of server. `download_mb` is what the first sign-in downloads. `pastes_code` means you copy something back: a code, or for `chatgpt` the whole address. `other_way_to` is set on a second way to sign in to a plan that is also listed, and names that one. `codex` is left out on a server its program can't run on.
- `plan` is `{id, title, connected, account, model, in_use}` or null. `connected` is false once the company ends the sign-in. `account` can be blank, an empty `model` means the usual one, and `in_use` means `curator.provider` is `plan`. A finished sign-in makes the plan the AI in use and clears `curator.model`, `curator.agent_model`, `curator.api_key` and `curator.openai_base_url`. A failed or cancelled one changes nothing.
- `sign_in` is `{id, phase, percent, url, code, message}` or null. `phase` is `downloading`, `opening`, `waiting`, `checking`, `done` or `failed`. `percent` is the download. `url` is the company's page and `code` what to type there, if anything. `message` says why it failed or, once `done`, why the plan can't be used just now.
- `{plan_id}/sign-in` -> 202 with the `sign_in` object, replacing any sign-in under way. 404 for an unknown plan, 409 when it has no program for this server. `chatgpt` waits 10 minutes, the others 15.
- `GET /api/plans/sign-in` -> the `sign_in` object or null. Poll it while a sign-in is under way.
- `sign-in/code` takes the code the company shows, or for `chatgpt` the whole address the browser landed on (1 to 4000 characters), and returns the `sign_in` object. 422 when the code isn't whole or no sign-in is waiting for one.
- `DELETE /api/plans/sign-in` -> 204. It cancels the sign-in.
- `PUT current` -> the same answer as `GET /api/plans`. A field you leave out stays as it is. `use` (only `true`) makes the signed-in plan the AI, clearing the same settings as a sign-in. 409 with no plan, or when `use` is sent for a plan that needs signing in again.
- `current/models` -> `[{id, name}]`, the plan's own list. 409 with no plan or when the company gives no list.
- `current/test` -> `{ok, message}`. 409 with no plan.
- `current/sign-out` -> `{revoked}`. It cancels any sign-in under way, forgets the plan and deletes its program. If the plan was in use, `curator.provider` becomes `none`. `false` means the company didn't confirm it.

## OpenRouter

```http
POST /api/openrouter/sign-in
POST /api/openrouter/sign-in/finish {code}
```

These need the owner's browser session.

- `sign-in` -> `{url}`, the OpenRouter page to open. It lasts 10 minutes.
- `sign-in/finish` takes the code OpenRouter shows, saves OpenRouter as the AI provider, tests it and returns
  `{ok, message}`. 422 when the sign-in has expired, the code is refused or OpenRouter doesn't answer.

## Movie nights

One shared row for two or more people, removed when it ends.

```
POST  /api/movie-nights/preview {user_ids, mood?, skip?}
POST  /api/movie-nights {user_ids, mood?, ends?, date?, picks?}
PATCH /api/movie-nights/{collection_id} {ends, date?}
```

- `user_ids` is two or more people who are switched on and not paused; otherwise 422.
- `mood` is up to 500 characters and needs a connected AI.
- `ends` is `tonight` (default), `sunday`, `next_sunday` or `date`. `date` is the last evening, within 30 days. The row is removed after 06:00 the next morning, server time.
- `preview` -> `{titles: [{tmdb_id, title, year, minutes, rating_key, reason}], unreadable, message}`. It writes nothing to Plex and saves nothing. Pass shown `tmdb_id`s as `skip` for others.
- `POST` -> 201 `{collection_id, ends_at, run_id}`. `picks` is the previewed list, and every run checks it again.
- A row in `GET /api/collections` has `movie_night`, `ends_at` and `night_films` (title and year). Its people, mood and films can't be edited. Delete it to end it early.

## Suggestions

```http
GET  /api/suggestions
POST /api/suggestions/check
POST /api/suggestions/{id}/accept
POST /api/suggestions/{id}/decline
```

- `GET` and `check` -> `{suggestions: [{id, kind, collection_id, title, reason, made_at}]}`. `kind` is `fewer_people`, `refresh_days`, `turn_off` or `new_agent_row`. `new_agent_row` needs a connected AI, which does nothing else here. `GET` returns none while `rows.suggest_enabled` is off.
- `check` counts the rows again, with at most one AI call, made only to suggest a new row. 409 while another check is running or while suggestions are off.
- `accept` -> `{kind, collection_id, new_row}`. `turn_off` and `refresh_days` are saved as ordinary row edits. `fewer_people` and `new_agent_row` change nothing and stay open: open the row's audience, or fill a new row from `new_row` (`{name, agent_prompt}`). A new row's suggestion goes when a row of that name is created. 409 when it was already answered or no longer applies.
- `decline` -> 204. The same kind for the same row stays away for 90 days.

## Ideas for rows

```http
GET  /api/row-ideas
POST /api/row-ideas
```

Owner browser session only: an API token is refused, because a search can use the owner's AI plan.

- `POST` -> 202 `{run_id}`. It starts a search with the connected AI, writes nothing to Plex and saves no row. 409 with no AI that can be used (none connected, or an AI plan that signed you out), before the libraries have been read, or while a search is running.
- `GET` -> `{run, ideas, found_at}`. `run` is the newest search, `{id, status, steps, tokens, error, started_at, finished_at}`, or null. Poll while its `status` is `running`. It ends `ok`, `failed` or `capped`, and `error` says why.
- `ideas` are from the newest search that found some, best first, up to 6: `{name, scope, why, facts, prompt, titles: [{tmdb_id, media, title, year, rating_key}], media, max_runtime, min_year, max_year, show_days}`. `scope` is `everyone` (an AI row with `prompt` as its request) or `person` (a row picked for each person). `facts` are the counts the idea rests on.

## System, jobs and libraries

- `GET /api/system/version` -> `{current_version, latest_version, update_available, install_type, git_sha, git_branch}`. Owner only. `git_sha` and `git_branch` identify which build a `:dev` image is, and are empty on a source checkout.
- `GET /api/system/image-provider` -> `{capable, provider, reason}`. Whether the AI provider can generate poster images.
- `GET /api/system/logs?level=&q=&limit=&context=` returns parsed, redacted log lines. `level` (default `DEBUG`) means that level or louder, `limit` is 1-5000 (default 1000), and `q` is matched against the message and its source. `context` (0 to 20, default 0) also returns that many lines either side of each match, taken from INFO and louder. `limit` and `total_matched` count the matches, not those extra lines. `GET /api/system/logs/download` returns all log files as a zip with credentials, addresses and this server's machine id removed. The live view strips credentials only.
- `GET /api/system/libraries` -> `[{key, title, type, has_clips}]`. `has_clips` is true for the libraries chosen for
  Row in Plex, the only ones a Titles to ask for row builds in.
- `GET /api/library/status` -> `{enabled, titles, films, ready, problem, reading, live, checked_at, updated_at}`. Owner only. `titles` are held (`films` of them films), `ready` have been read for [Similar titles in your library](../guides/title-sources.md#from-your-library), and `problem` says why reading has stopped, or is null. `reading` is true during a full check, `live` while Plex is reporting changes, `checked_at` is the last full check and `updated_at` the last reported change picked up. It calls neither Plex nor anything else.
- `GET /api/library/search?words=&media=movie|show&min_rating=&genre=&age_rating=&country=&year_from=&year_to=&max_minutes=&sort=` -> `{named, close, found, alike, alike_to, how, total, understood}`. Owner only. No AI and no Plex call.
  - `named` have every word in their name, `close` are spelled almost like the words when no name has them, and `found` are the other matches. `how` is `description`, `words`, `alike` or `filters`.
  - When `words` are exactly the name of a title held (ignoring case, accents and punctuation) and titles can be compared, `alike` holds up to 12 titles most like it, through the same filters, `media` and `sort`, and `alike_to` is its `{title, year}`. A title in `named` is not repeated in `alike`, and one in `alike` is not repeated in `found`. Otherwise `alike` is empty and `alike_to` is null.
  - "like" and a title, and "not", "no", "without" or "except" and a title, genre, person or thing, are read out of `words` when the meaning is clear. A thing is read only after other words, so `no zombies` on its own is searched as typed. `understood` is then `{words, parts: [{kind, name, rest}]}`, else null: `words` are the ones left, `kind` is `like`, `without` or `media`, and `rest` is the search without that part. With no words left and no `like`, it answers as it does for filters alone.
  - `words` (up to 300 characters) is optional once a filter is set. Without it, `named` and `close` are empty, `found` holds up to 48 titles and `total` is how many fit. With words, `total` is null.
  - `min_rating` (0 to 10, 0 is none) is IMDb's score, and leaves out titles with none. `genre`, `age_rating` and `country` take one value each; `year_from` and `year_to` are 1850 to 2200. `max_minutes` (1 to 600) is the longest film or usual episode of a show, and leaves out titles with no length.
  - `sort` is `best` (default), `imdb`, `newest`, `added` or `shortest`. Titles with no value to sort by go last.
  - 422 with neither words nor a filter, or when `year_from` is after `year_to`.
  - Each title is `{tmdb_id, media, title, year, genres, summary, rating_key, imdb, rt_critic, rt_audience, content_rating, minutes}`. The three scores are 0 to 10 or null, and `minutes` is null when Plex gives no length.
- `POST /api/library/search/read {words, media?, min_rating?, genre?, age_rating?, country?, year_from?, year_to?, max_minutes?, sort?, leave_out?}` -> `{found, read: [{key, name}]}`. Owner browser session only: an API token is refused, because it uses the owner's AI. The AI reads `words`, and `found` holds up to 24 titles in the library that fit, in `sort` order (`best` by default). One AI call, kept in memory for the same search again.
  - `read` is what the AI understood beyond the filters sent, such as `{key: "genre", name: "Thriller"}`. Send a `key` in `leave_out` to search without that part, with no new AI call.
  - 409 while `library.ai_search` is off, or when no AI is connected, it can't answer or it is still reading 3 other searches. `detail` says which. 422 when `words` is blank.
- `GET /api/library/alike/{movie|show}/{tmdb_id}?media=` takes the same parameters except `words` and returns the same shape, with `how: "alike"`. 409 when the title can't be compared.
- `GET /api/library/filters?media=` -> `{genres, age_ratings, countries, year_min, year_max, rated}`, what the titles can be filtered by. `rated` is how many have an IMDb score. Owner only, no Plex call.
- `GET /api/system/libraries/{key}/collections` -> `[{title, on_shelf}]`. Other tools' managed collections in a library, to place a row next to (rows use `hub_anchor[library].row` for each other). One with `on_shelf: false` is promoted nowhere and can't be an anchor.
- `GET /api/system/owned-collections` -> `{collections: [{library, title, label, rating_key, kind, slug, orphan}], total, orphans}`. Every Shortlist collection on Plex, found by its label or its title marker. `orphan` means Shortlist's records no longer have that person or shared row. A collection with no label has `label: ""`, and an unlabelled shared one has `slug: ""`.
- `GET /api/system/backups` -> `[{name, size_bytes, created_at}]`. `POST /api/system/backups` -> `{name, size_bytes}`.
- `POST /api/system/backups/restore {name}` -> `{restored, message, privacy_note}`. It queues the restore, applied when the container next starts, before anything opens the database, after a pre-restore copy. A restore still waiting a day later is dropped. `GET` on the same path -> `{pending: {backup, requested_at} | null}`. `DELETE` -> `{pending: null}` and cancels the waiting restore.
- `GET /api/system/jobs?kind=&limit=&before_id=&status=&exclude_routine=` -> `[{id, kind, payload, result, status, attempts, max_attempts, detail, error, created_at, started_at, finished_at}]`. Background maintenance history, newest first (`limit` 1-200, default 25). `status=active` is queued or running; `before_id` pages back. Runs have their own page.
  - `kind` narrows to one job type.
  - `status` narrows to `queued`, `running`, `done` or `failed`. Anything else is refused with 422.
  - `exclude_routine=true` drops the high-volume automatic kinds unless they failed.
- `GET /api/system/jobs/catalog` -> `[{kind, label, description, manual, trigger, scheduled, next_run, last, total, queued, running, failed, failed_alert_id}]`. Every job Shortlist can run, with its schedule, tallies and most recent run. `failed` counts the failures no later success has made good; `failed_alert_id` is the id of the bell's one alert for them, null when this kind has none. `user.hide`, `user.restore` and `row.reconcile` run inside `assistant.converge` and are listed only while the history still holds jobs of them.
- `GET /api/schedule` -> `{jobs[{kind, label, setting, cron, using_default, default_cron, optional, writes_plex, next_run}], rows[{cron, rows[], next_run}]}`. Everything on a timer, with rows grouped by shared cron. `cron` is the effective one with defaults resolved. `default_cron` is the built-in it falls back to when nothing is stored, and `using_default` says whether it is running on that. Read-only: edit crons through `PUT /api/settings` and `PATCH /api/collections`.

`POST /api/system/jobs {kind, payload?, background?}` returns the job after an inline drain, or as soon as it is queued when `background` is set.

- Only these kinds may be triggered by hand, and all take no target: `sync.users`, `sync.history`, `sync.check`, `privacy.sync`, `backup.take`, `library.index` (reads changed libraries into the searchable copy Shortlist keeps in `library.db`; changes nothing on Plex), `trailers.choose` (has your AI pick titles for each person's Titles to ask for row, then queues `trailers.prepare`, which writes and removes the clips on Plex), `email.send` (sends the picks email to whoever is due; changes nothing on Plex), `watchlists.read` (reads everyone's Plex Watchlist and, if you chose it, asks your download apps for titles you don't have; changes nothing on Plex), `maintenance.prune` (retention trim of old runs, play history, log lines and expired caches; does nothing on Plex) and `rows.visibility` (puts each row on the shelves its day schedule asks for; a row on its day off is hidden and its collection kept; filters are re-merged before anything is shown) and `themes.rotate` (gives each person on an Explore row their next theme and each due AI row its new list; changes nothing on Plex) and `movie_night.end` (removes movie night rows that are over) and `rows.suggest` (checks how the rows are used and updates the suggestions; changes nothing on Plex).
- Every other kind is queued by Shortlist itself and is refused here with 422. `GET /api/system/jobs/catalog` lists the kinds and says which are `manual`.
- `payload: {"dry_run": true}` previews without changing anything on `sync.check`, `privacy.sync`, `rows.visibility`, `themes.rotate` and `email.send`. The other kinds have no preview, and a dry run of one is refused with 422.
- Queued work waits for any run in progress, is retried with backoff, survives a restart, and raises a notification if it gives up.

## Runs

```
GET    /api/runs?limit=&collection=&before_id=
GET    /api/runs/summary
GET    /api/runs/{id}
GET    /api/runs/{id}/users/{user_id}/trace
GET    /api/runs/{id}/rows/{slug}/trace
GET    /api/runs/{id}/log?after_seq=&format=json|text
POST   /api/runs {user_ids?, collection_ids?, dry_run?} -> 202 {run_id}
POST   /api/runs/{id}/cancel
DELETE /api/runs
```

- `GET /api/runs` (`limit` 1-200, default 50) is newest first, and `before_id` pages backwards. Every run carries `privacy`: `{can_see_others, unreadable_filters, filters_not_enforced, unchecked, write_failed, left_alone}`, each a list of account names:
  - `can_see_others`: can see other people's rows, and Plex refuses hide rules for the account.
  - `unreadable_filters`: Plex cannot read the account's share filter.
  - `filters_not_enforced`: Plex is not applying the filter Shortlist wrote.
  - `unchecked`: has a Restriction Profile the run could not check.
  - `write_failed`: the share-filter write failed.
  - `left_alone`: you chose not to manage this account's sharing, so it sees every row.
- `GET /api/runs/summary` returns `{total, ok, error, last_finished, last_status, warned, newest_warned, unresolved}`. `warned` counts the `ok` runs that list an account under any of those names but `left_alone`, and `newest_warned` is the latest of them as `{id, privacy}`, or `null`. `unresolved` is the newest run with failures that no later run has made good by rebuilding the same people and rows, as `{id, started_at, failed, alert_id}`, or `null`. `failed` says who failed and is empty when the whole run did. Send `alert_id` to `POST /api/notifications/dismiss` to dismiss it.

  `privacy` is null when the run did not measure it, and always for a dry run. Every list except `can_see_others` is null when the run did not record it and `[]` when it found nothing. A finding never changes `status`.
- With everyone paused, `POST /api/runs` answers 409 when it names rows or people. Naming neither still checks every account's privacy.
- A run's `stats.requested` is what it was asked to cover, `{user_ids, collection_ids, dry_run}` with null meaning everything. The run page's **Run again** sends it back to `POST /api/runs`. Assistant runs have none.
- `GET /api/runs/{id}`: each user carries `status`, `error`, `shareable_error` (`error` with credentials, addresses and the machine id masked; shared rows carry it too), `reason` (why a `skipped` user built nothing), `has_trace`, `cost`, and `exclusions_skipped` (slugs of the rows whose don't-repeat or keep-out rules were set aside for that person, `[]` when none were and on older runs).
- `cost` is that person's timing and token spend for this run, `null` when not recorded. When present it is `{setup_ms, rows: {row_slug: {duration_ms, blocked_ms}}, pools: [{label, tokens, exa_searches, duration_ms, rows}]}`.
  - `setup_ms` and `pools` are spend shared by all the person's rows (history fetch and candidate gather).
  - Each row's `duration_ms` is wall-clock including `blocked_ms` (time waiting on the shared Plex write lock at concurrency above 1), so its own work time is `duration_ms - blocked_ms`.
  - Tokens are per pool. `pools[].rows` names every row slug that drew on a pool.
- `users/{user_id}/trace` -> `{username, display_name, status, error, reason, trace, breakdown}`. The full per-person trace. `trace` is `{}` when none was recorded.
  - It holds history (true distinct-title watched totals per library, split by media type), seeds with each seed's weight ingredients, each source's queries and returns tagged with their fate (`kept`, `already_watched`, `not_in_your_libraries`, `excluded_genre`, `lost_ranking_cutoff`), the web-search and RAG prompts, and resolved versus hallucinated titles. The AI's resolved proposals carry the same fate.
  - `error` and `reason` cover a failed or skipped person. `breakdown` is the delivered picks per library.
  - A cold-start user carries a trace too (their thin history plus a synthetic `cold_start` source, whose `drawn_from` lists `popular`, `season` and/or `theme`), and `has_trace` is set.
- `rows/{slug}/trace` is the same pipeline trace for one shared row, with the row's title served as `username` and `display_name`. `{}` when none was recorded.
- `log` is the run's activity feed. `after_seq` returns only what is new. `format=text` is the download.
- `DELETE /api/runs` permanently clears the run list and step-by-step logs. It keeps Plex rows, saved picks, watched-pick counts and the delivery records needed for future watch tracking and row cleanup. 409 while any run is queued or running.

Every run carries a `stats` object, written when it finishes. The keys most worth reading:

- `users_ok`, `users_error`, `users_skipped`: people built, failed, and skipped without error.
- `shared_ok`, `shared_error`, `shared_skipped`: the same for shared rows, which the three counts above leave out.
- `titles_added`, `titles_removed`: titles that entered or left everyone's rows this run.
- `rows_swept`, `shares_updated`: rows removed because Plex could not hide them, and share filters written.
- `titles_requested`: titles sent to Radarr, Sonarr or Overseerr. `requests_queued` is how many a run chose to hold for approval, and `requests_waiting` is the part of that which really waits on the Requests page now (the rest was already requested or already in the library). `requests_wanted`, `requests_pool`, `requests_examined` and `requests_lookups` say how many candidates were wanted, pooled, looked at and looked up. `requests_by_row` splits that per row, and `requests_warnings` lists anything a source reported.
- `llm_tokens`, `llm_output_tokens`, `llm_tokens_by_step`, `exa_searches`, `exa_cache_hits`: AI and web-search spend.
- `ai_posters_made`, `ai_posters_failed`: AI poster images drawn, and asked for and not got. A cached poster counts as neither.
- `promotion_blockers`, `error`, `dry_run`: why nothing was promoted, the run-level error, and whether it was a dry run.
- `unhideable_rows`, `unreadable_filters`, `filters_not_enforced`, `privacy_unchecked`, `privacy_write_failed`, `privacy_left_alone`: the privacy findings behind a run's `privacy` field. A key is absent when the run did not measure it, and `{}` or `[]` when it measured and found nothing.

## Catalogs

```
GET /api/catalogs/settings
GET /api/catalogs/templates
```

`settings` -> `[setting definitions]`: every setting Shortlist knows, with its options, numeric range, prerequisites and what changing it affects. `templates` -> `[row template definitions]`: the templates Add a row offers, with their creation defaults. Both require the owner browser session. They describe what exists and carry none of your values, except that a template's row name is in the language set in `row.language`.

## Requests

```
GET  /api/requests?status=&sort=&wanted_by=&media_type=&min_rating=&min_votes=&language=&q=&limit=&offset=
GET  /api/requests/ids?status=&sort=&wanted_by=&media_type=&min_rating=&min_votes=&language=&q=
GET  /api/requests/watchlists
GET  /api/requests/asked?days=30|90
GET  /api/requests/status
POST /api/requests/send {ids, dry_run?}
POST /api/requests/reject {ids, dry_run?}
POST /api/requests/restore {ids, dry_run?}
POST /api/requests/delete {ids, dry_run?}
POST /api/requests/clear {ids, dry_run?}
POST /api/requests/{candidate_id}/request-again -> {id, status: "pending"}
POST /api/requests/hold-preview {media_type?, genres[], tags[], except_companies[]?, except_min_rating?}
GET  /api/requests/tmdb-companies?q=
GET  /api/requests/row-sources?pattern=&row_id=
```

- `GET /api/requests` returns one page of one tab of the Requests page: `{items, total, counts, languages, people, media}`. An item's `waiting_reason` is set when a Watchlist title waits only for someone's weekly limit.
  - Each item's `watchlist` is `[{name, since, offered: ""|"email"|"trailer"}]`: who has it on their Plex Watchlist now. `since` is null for a title that was already on the list the first time Shortlist read it. `in_rows` and `emailed` name the people who have the title in their **Titles to ask for** row now, and those who were emailed it in the last 60 days. Both are empty for a title already sent or rejected, and while Watchlist requests are off.
  - `status` is `pending` (the default), `asked`, `suggested`, `sent` or `rejected`. `pending` is every title a run found or someone asked for. `asked` is the ones of those on someone's Plex Watchlist now. `suggested` is the rest of them, with the titles people are only shown in Plex or by email. An item's own `status` is `suggested` when it is only shown to people, and `pending` when a run found it or someone asked. `sort` is `recent` (the default), `rating` or `demand`. `limit` is 1 to 200 (default 100) and `offset` starts at 0. An offset past the end returns no items and the true `total`.
  - Every filter applies before paging. `wanted_by` repeats one `wanters` username per value and keeps a title any of them wanted. `media_type` is `movie` or `show`. `min_rating` and `min_votes` set floors. `language` is an ISO 639-1 code, and an empty value means titles with no language recorded. `q` (max 200) matches a title, a username or a display name. Omitted means no filter.
  - `total` counts the titles every filter matches. `counts` gives `{pending, asked, suggested, sent, rejected, needs_you}` with every filter except `status`. `needs_you` is `asked` while Watchlist requests are on, and `pending` while they are off. `languages` (`[{code, count}]`), `people` (`[{username, count}]`) and `media` (`{movie, show}`) count the chosen tab with every filter except their own, so choosing one value still shows the others.
  - Titles cleared from the Sent log are left out of everything.
  - `held_by` on an item is the request filter's reason for not sending it automatically (such as `genre Music`), and `""` when the filter doesn't hold it.
  - **Breaking change.** This was a list of up to 500 titles. To migrate, call once per `status`, page with `limit`
    and `offset` until you have `total` titles, and read them from `items`.
- `GET /api/requests/watchlists` -> `{active, read_at, unread: [{user_id, name, why: "not_friend"|"private"|"failed"}], feed_checked_at, on_schedule_only}`: whose Watchlist the last read could not see. `private` covers a hidden list and an empty one. `feed_checked_at` is when Plex's Watchlist feeds last answered, or null while they are not watched. `on_schedule_only` names the people the feeds don't show, who are only checked at each scheduled read.
- `GET /api/requests/ids` takes the same filters and returns the ids of every matching title as a list, in the same order and with no paging. The action endpoints take at most 1000 ids each, so send a longer list in several calls.
- `GET /api/requests/asked` -> `{totals: {shown, added, added_after_shown, in_library, watched}, people: [{user_id, name, shown, added, in_library, watched}], latest: [{user_id, name, media, tmdb_id, title, year, added_at, after: "email"|"trailer"|null, state: "in_library"|"sent"|"rejected"|"waiting"|"in_app"|"removed"|"", watched}]}`: what people added to their Watchlists. `days` is 30 or 90; omit it for all time. Counts are of person and title pairs. `latest` holds the newest 50. Titles that were on a Watchlist the first time it was read are left out. `in_library` is null when the libraries can't be read.
- `status` -> `{statuses: {request_id: "downloaded"|"downloading"|"queued"|"unmonitored"|null}, radarr: "ok"|"unreachable"|"off", sonarr: same, overseerr: same}`. Live download status for waiting and sent items. Requests go through Overseerr or through Radarr and Sonarr, so when `overseerr` is not `off` the other two are. Rejected items are skipped. `null` means the app doesn't track it. Each app's reachability is reported separately. `GET /api/requests` itself calls neither app.
- `reject` is permanent and changes waiting and suggested titles. A sent or already rejected id is skipped and not counted. `restore` un-rejects, making titles `pending` again. `delete` removes waiting and rejected titles, which can re-surface. It skips a suggested title, which is listed for as long as people are shown it. `clear` hides sent items from the log without un-sending them. The record stays, so the title isn't re-requested. With `dry_run: true`, all four return the count they would change and change nothing.
- `request-again` makes a sent title `pending` so it can be sent again. It requires the owner browser session and CSRF. It returns `404` for an unknown title and `409` when the title was not sent, or has a send Shortlist hasn't confirmed (resolve it under Sends we couldn't confirm first). Its finished sends are released, so the title can go out again. If auto-send is on, the next run may send it.
- `hold-preview` -> `{checked, waiting, held[{tmdb_id, title, year, reason, story, companies[{id, name}]}], unread, excepted[{tmdb_id, title, year, reason, exception}]}`. Which waiting titles of `media_type` (`movie`, the default, or `show`) these TMDB genre ids and tag ids would hold back from automatic sending. `genres` are ids from that kind's own TMDB genre list. `excepted` lists the matches the draft exceptions send anyway. `companies` are a held title's production companies. It saves nothing and returns 503 without a TMDB key. `unread` counts titles TMDB could not answer for.
- `tmdb-companies` -> `[{id, name, country, logo_path}]`. TMDB production companies matching `q`, for the studio exceptions: up to 20, an exact name first, then names starting with `q`. A `q` under 2 characters returns `[]` without asking anyone. It returns 503 without a TMDB key.
- `row-sources` -> `{overseerr, radarr, sonarr: "connected"|"unreachable"|"off", complete, problems[], seerr_requests, seerr_requesters, seerr_linked, servers[{kind, name, is4k, tag_requests}], tagged_movies, tagged_shows, people[{user_id, display_name, linked, ready}], tags[{label, source: "overseerr"|"pattern"|"override", user_id, display_name, titles, ambiguous}]}`.
  - It is the "Your requests" row's setup check. It reads every configured source once and writes nothing.
  - `pattern` (max 128) previews an own-tag pattern such as `req-{username}`, `row_id` names the row being edited, and `tags` lists every requester tag found with who it resolved to.
  - `servers` is each Radarr/Sonarr server Overseerr sends to and whether its Tag Requests option is on.
  - `complete` is false when a configured source could not be read, with the reason in `problems` and that source reported `unreachable`, never a 500.

A request candidate carries the Arr's `titleSlug` once sent (`arr_slug` on `GET /api/requests`), which the Sent log deep-links to. `sent_via` (`radarr`, `sonarr` or `overseerr`) names the app the newest successful send of a sent title went to, and is null when no send was recorded. It also carries TMDB's `poster_path` (such as `"/abc.jpg"`, or `""` when TMDB has no artwork) and `overview` (`""` when TMDB has none). Both backfill on the next run that re-surfaces the title. A title on an Arr import-exclusion list is flagged `excluded` and never auto-sent. `clear` sets a `hidden` flag on a sent entry and keeps the record that stops a still-downloading title being re-requested.

Manual, scheduled and assistant sends share one reservation per title. A reserved or uncertain title cannot be sent again through a different path or by dismissing it. Conflicting manual sends return `409`. The owner can list the claims whose outcome is unknown and release one after checking the destination service:

```
GET  /api/requests/acquisition-claims?limit=100&offset=0 -> {items, next_offset}
POST /api/requests/acquisition-claims/{claim_id}/release {review_token, expected_status: "outcome_unknown"|"succeeded", checked_destination: true} -> {id, status: "released"}
```

The list returns only claims with status `outcome_unknown`. Release accepts `outcome_unknown` and `succeeded`. These recovery routes require the owner browser session, and release also requires CSRF. A changed review token or status, or an active claim, returns `409`. Releasing a claim sends nothing. It makes the title sendable again, and it keeps waiting on the Requests page for a normal send. See **Requests → Sends we couldn't confirm** in the browser.

## Email

The settings themselves are `email.*` keys, saved with `PUT /api/settings`. Each person's switch is `email_picks` on `PATCH /api/users/{id}`: `true` or `false`. In responses it can also be `null`, which follows `email.audience`: `everyone` emails them, `chosen` does not. `true` is chosen and `false` is never emailed. `email_address` on the same request sends their email somewhere other than their Plex address: one address, or up to 5 with `;` or `,` between them, kept with `; ` between. `""` clears it, and a part that is not an address answers `422`. `GET /api/users` returns it to you in full. No other response holds a whole email address of theirs.

```text
GET  /api/email
POST /api/email/preview        # {"user_id": 1, "ready_count": 3, "count": 2}
POST /api/email/test           # optional body: as for preview
POST /api/email/requests/preview  # {"user_id": 1, "email": "asked", "own": {}}
POST /api/email/requests/test     # the same body
GET  /api/email/template       # ?email=picks, asked or arrived
POST /api/email/template/ask   # {"template": "...", "change": "Make the headings blue"}
POST /api/email/send           # {"user_ids": [1, 2]}
POST /api/email/image         # multipart: file
GET  /api/email/image
DELETE /api/email/image
POST /api/email/lookup
POST /api/email/connect
POST /api/email/disconnect
POST /api/email/microsoft/start
POST /api/email/microsoft/check
GET  /api/email/stop?t=<token>
POST /api/email/stop?t=<token>
```

- `GET /api/email` -> `{provider, connected_as, providers: [{id, name, how, password_url}], watchlist_mode, safe_mode, addresses_read, people: [{user_id, name, chosen, restricted, address, stopped, last_sent}], default_sender_name, send_time, image_version, next_send}`. `chosen` is that person's `email_picks`. `address` is masked, like `a***@example.com`, or null. `stopped` is true when they are off because they pressed **Stop these emails**. `last_sent` is the day of their last email, or null. It asks plex.tv each time. `default_sender_name` is who the email is from while `email.from_name` is empty, and `send_time` is when the send job runs, as `HH:MM` on the server's clock, or null. `provider` is `""` until an account is set up, `connected_as` is the sending address or null, and `how` is `app_password`, `sign_in` or `manual`. `image_version` is null without an image, and changes when the image does. `next_send` is when the next scheduled email goes, from the saved settings, as a local date and time without a zone, like `2027-01-01T06:00`. It is null when the email is off, paused, unscheduled or nobody gets it.
- `POST /api/email/preview {user_id, ...}` -> `{subject, inbox_line, heading, standard_intro, standard_ready_text, standard_ready_heading, standard_ready_button, standard_ask_heading, standard_ask_button, titles, ready, html, template_problem, stop_line_added}`, what one person would get now. Nothing is sent or recorded, and no AI is called. `ready` holds the titles ready to watch and `titles` the ones to request, each `{title, year, media, reason, poster_url, genres, rating_key}`. The `standard_*` fields are the words used where yours are empty. `html` is the email as it would be sent, with its image and library posters read from this server. No title is looked up for it, so each **IMDb** link in it goes nowhere, and a title to request shows a score only when Shortlist already has MDBList's answer for it. Besides `user_id`, send any of these to preview values you have not saved: `ready_count`, `count`, `media`, `one_of_each`, `reasons`, `genres`, `request_in`, `subject`, `inbox_line`, `heading`, `note`, `standard_words`, `ready_heading`, `ready_button`, `ready_text`, `ask_heading`, `ask_button`, `intro`, `closing`, `style`, `button_color`, `request_button_color`, `imdb_links`, `kind_labels`, `descriptions`, `image_position`, `image_url`, `from_name`, `public_url`, `template_mode` and `template`. `template_problem` is null, or `{line, message, refused}` when something is wrong with your own template. With `refused` true, saving it would be refused and `html` is `""`. With `refused` false, the template can't be filled in for this person, and `html` is the Standard email, which is what they would be sent. `stop_line_added` is true when your template leaves out the link that stops the emails and Shortlist adds its line.
- `POST /api/email/image` takes one image of up to 8 MB as the form field `file`, scales it to at most 1120 pixels wide and keeps it in the config folder in place of any before. It returns `{ok, image_version, image_url}`. Uploading or removing the image clears `email.image_url`, so `image_url` is `""`. Something that is not an image answers `422`, and one that is too big `413`. `GET` returns the image, or `404` without one. `DELETE` removes it and returns the same three fields.
- `GET` and `POST /api/email/stop` are the **Stop these emails** link and need no sign-in; a sign-in proxy must let them through. `GET` shows a page with one button and changes nothing. `POST` switches that person's email off. A link that names nobody answers `400`.
- `POST /api/email/test` -> `{ok, message}`. Sends one email to your own address (the one you typed for yourself, else your Plex account's), using the saved settings. With a body like the preview's, it sends you what that person would be shown, with the values you have not saved. It always goes to your address, with your own stop link, which `public_url` in the body does not change. An unknown person answers `404`. A template that saving would refuse gives `ok: false` with the mistake, and nothing is sent. One that can't be filled in for the person shown sends the Standard email, and `message` says why.
- `POST /api/email/requests/preview {user_id, email, own, ...}` -> `{subject, heading, standard_subject, standard_heading, standard_text, standard_button, html, template_problem, stop_line_added}`. One of the two emails about a request, as that person would get it: `email` is `asked` for "We got your request" and `arrived` for "Ready to watch". For `asked` it shows the newest title they are still waiting for, for `arrived` the newest of theirs that arrived, and without one a sample title. `own` holds that email's own `subject`, `heading`, `note`, `text`, `button`, `closing`, `template_mode` and `template`, and `{}` uses the saved ones. These are shared with the picks email and can be sent beside `own` when they are not saved: `ready_button`, `style`, `button_color`, `image_position`, `image_url`, `imdb_links`, `genres`, `from_name`, `public_url` and `on_ready`. `html`, `template_problem` and `stop_line_added` are as for `/api/email/preview`.
- `POST /api/email/requests/test` -> `{ok, message}`. Takes the same body and sends that email to your own address, as `/api/email/test` does. `message` says when the title in it is a sample.
- `GET /api/email/template` -> `{starter, values: [{name, description}], title_values: [{name, description}], versions: [{saved_at, template}]}`. `email` in the query is `picks` (the default), `asked` or `arrived`, and the values and versions are that email's. `starter` is a template to start from, which looks like the Standard email with your saved settings. Send `style`, `button_color`, `request_button_color`, `image_position` or `descriptions` (`true` for the layout with what each title is about) in the query to use those instead. `versions` holds the last 10 templates you replaced, newest first.
- `POST /api/email/template/ask {template, change, email?}` -> `{template, said}`. Asks your AI to change the template and saves nothing. `email` is as for `GET`. It needs your browser session, not an API token. `change` is up to 1,000 characters. It answers `409` without a working AI, and `422` when the AI can't be asked, changes nothing or writes a template that does not work.
- `POST /api/email/send {user_ids}` -> `202 {job_id}`. Sends the email now to those people, even while it is off or not due. Someone who stopped the emails or has an age limit gets nothing, and nobody does while `paused_all` is on. It answers `409` while another send is queued or running, without a connected email account, or if one of those people is switched off, paused or not on the server. The job says how it went.
- `POST /api/email/lookup {address}` -> `{server, port, security, username, provider}` or null. `provider` names the provider the address belongs to, when there is one; for Outlook while its sign-in is not offered, the other fields are blank. Only the address's domain leaves your server.
- `POST /api/email/connect {provider, address, password?, server?, port?, security?, username?}` -> `{ok, message}`. Signs in without sending, and saves the account only if that works. `server`, `port`, `security` and `username` apply to `other`. A blank password keeps the saved one for the same account on the same server.
- `POST /api/email/disconnect` -> `{ok, message}`. Removes the account and turns every email off.
- `POST /api/email/microsoft/start` and `/check` answer 404: Outlook sign-in is not offered yet.

## Row in Plex

The clip's words are `trailers.*` keys, saved with `PUT /api/settings`.

```text
GET  /api/trailers
GET  /api/trailers/setup?folder=
POST /api/trailers/on
POST /api/trailers/off
GET  /api/trailers/clip.png?heading=&line=
```

- `GET /api/trailers` -> `{on, libraries, folder, films, shows, waiting, removing, missing_on_file, no_access, safe_mode, paused, preparing, last, email_account}`. `libraries` holds names and `folder` is the clips folder as Shortlist sees it. `waiting` counts clips Plex has not listed yet. `removing` is true while the row is off and clips are still being removed. `paused` is true while Shortlist is paused, so no clip is added or removed. `preparing` is true while a preparation is waiting or running. `last` is `{at, added, removed, problems}` from the last preparation, or null. `email_account` is true once an email account is connected.
- `GET /api/trailers/setup` -> `{films: [{key, title}], shows, film_library, show_library, folder, to_share, needs}`. It writes nothing. `folder` is one next to the libraries, or else one both open at the same path. It is empty when Shortlist and Plex share none, and `to_share` then names one of Plex's to add. `needs` lists what stops the row being turned on. `?folder=` is the shared folder as Shortlist sees it.
- `POST /api/trailers/on` with `{film_library, show_library, folder, emails}` turns the row on, or changes its libraries. A null library leaves that kind out. `emails: true` also switches on `email.on_request` and `email.on_ready`, and answers 422 without a connected email account. 409 says what has to be sorted out first. Answers as `GET /api/trailers`.
- `POST /api/trailers/off` turns it off and removes the clips. 409 in safe mode. Answers as `GET /api/trailers`.
- `GET /api/trailers/clip.png` -> a picture of the clip with those words. An empty line is the standard one.

## Events and notifications

- `GET /api/events` is an SSE stream.
- `GET /api/events/log?scope=&scope_prefix=&plex_writes=&errors=&include_cleared=&limit=&before_id=` (`limit` 1-1000, default 200) -> `[{id, ts, level, scope, message}]`, the audit feed. `before_id` is a cursor, since events are appended while you read. `scope_prefix` matches scopes that start with it (case-insensitive on SQLite). `plex_writes=true` keeps only the scopes that record a write to Plex or plex.tv, including those of a dry run (they carry `message.dry_run: true`) but leaving out uninstall previews. `errors=true` keeps only the errors recorded outside a run that no other alert covers, which is what the bell's error alert counts, leaving out any you have cleared unless `include_cleared=true`. Filters combine.
- `POST /api/events/errors/clear {through_id}` -> `{cleared_through_id}` hides the errors up to that event id from `errors=true` and the bell. Send the newest id you have seen. Nothing is deleted, and the mark only moves up.
- `GET /api/events/errors/cleared` -> `{cleared_through_id, hidden}`: `hidden` is true while clearing is leaving any error out of the list.
- `GET /api/notifications` -> `{items[]}`. `POST /api/notifications/dismiss {id}` dismisses one alert.
- `GET /api/notifications/whats-new` -> `{version, releases[{version, url, published_at, notes}]}`: the release notes the owner has not read since upgrading, newest first, taken from the GitHub releases. Empty on a fresh install, on a downgrade, and once closed. `POST /api/notifications/whats-new/seen {version}` records the newest release the dialog showed and never moves backwards. A version newer than the running build is refused (422).

Two notifications:

- "Playback tracking is offline" is raised when the PMS notification socket has been unreachable for 45+ minutes. It can't be dismissed (like "Runs are paused"), clears itself on reconnect and returns on a new outage. The listener retries indefinitely, backing off from 5s to 120s, and a connection has to survive 60s to count as recovery. An unreachable but configured Plex counts as an outage, an unfinished install doesn't. Finished watches are still credited. What stops is the partial-watch signal, which only the live socket can see.
- "A scheduled job didn't run" (several at once read "N scheduled jobs didn't run") is raised when a scheduled job was skipped for starting too late, typically because Shortlist was busy. It can be dismissed, covers the last day, and a later miss shows it again. The job runs again at its next scheduled time. Row runs are never skipped for starting late.

The audit feed records each skip as `schedule.missed` (warning) with `job` (the job id), `name` (its label on the Activity → Jobs tab, when it has one), `scheduled_for` (when it was due, UTC) and `late_by_s`.

A scheduled run or job that could not be started at all, for example because the database stayed locked, is recorded as `schedule.failed` (warning) with `job`, `name` and `scheduled_for`. The bell shows "A scheduled job didn't start", and the webhook sends it as `job.skipped`.

These scopes describe what a pass did to Plex. Each can come from a run (carrying its `run_id`) or from a background job, which carries `job` (`privacy.sync`, `user.restore`, `rows.visibility`, `run.promote` or `sync.check`) and a null `run_id`.

- `run.privacy_sync` (info): one per account written, with the account and each field's before and after.
- `run.sweep` (warning): one per pass, listing the rows deleted because no share filter could hide them.
- `run.demote` (info): one per pass, listing the rows taken off Home, with the reason.
- `run.orphan_delete` (warning): one per pass, listing the orphaned rows deleted because their label names no one Shortlist knows.

The first four are added as each change is made and updated in place as the pass goes on, so a run that fails or is killed part way still shows what it had done.

A run also records `run.shared` (one per shared row) and `run.hub_order` or `run.hub_unplaced` (one per Recommended shelf change) as it goes. A job records shelf changes as `shelf.order` or `shelf.unplaced`.

## Outgoing notifications

Set up in Settings → Connections → Webhook (`notify.webhook.url`, `notify.webhook.auth_header_name`, `notify.webhook.auth_header_value`, `notify.webhook.enabled`, `notify.webhook.events`).

Each event in `notify.webhook.events` POSTs JSON `{source, version, id, severity, title, message, event, path, sent_at}` to one webhook, plus `content` and `text` carrying "title\nmessage" for Discord and Slack.

- Events: `run.started`, `run.finished`, `run.partial`, `run.failed`, `run.stopped`, `job.started`, `job.finished`, `job.failed`, `job.skipped`, `privacy.exposure`, `person.joined`, `requests.waiting`, `update.available` (and `test` for the button). Default `["run.partial", "run.failed", "privacy.exposure"]`. An unknown name is a 422.
- `run.failed` is a run that recorded an error of its own, or in which nothing succeeded. `run.partial` is a run where some people or shared rows failed and others succeeded.
- Dry runs and dry-run jobs send nothing.
- `job.started` and `job.finished` skip routine jobs (`watch.reconcile`) and retries. A scheduled `privacy.sync` never sends `job.started`, and one that changed nothing never sends `job.finished`.
- `job.failed` means out of retries. `job.skipped` is a scheduled job that did not run: APScheduler dropped it for starting too late, or Shortlist could not start it. `notify.send` never reports on itself.
- `privacy.exposure` is a count of accounts, never names, repeated at most once a day while true.
- `person.joined` is sent after a run, a `privacy.sync` or a `sync.users` job that finds new accounts on this server. It counts them and how many are on. An account with a Plex restriction profile, or one this server isn't shared with, isn't counted.
- `requests.waiting` is sent after a run when more titles wait than last time. `update.available` is sent once per version.
- No message carries a person's name, a job's detail, or a job's error.
- Delivery uses the job queue, so it is retried with backoff.
- `notify.webhook.url` is a secret. It is stored encrypted, redacted from `GET /api/settings`, and stripped of its path and query in any error text (logs, job errors, the audit trail, the support bundle).
- `notify.webhook.auth_header_value` is a secret too. It is sent as `<auth_header_name>: <value>` on every POST when both it and the name are set, and removed from any error text. The name must be a valid header name or blank (default Authorization; blank sends no header). The value must be printable text with no leading or trailing spaces, or the save is a 422.

## Settings and connections

```
GET/PUT /api/settings
POST    /api/settings/test/{plex|tautulli|tmdb|llm|radarr|sonarr|overseerr|mdblist|trakt|exa|searxng|keenable|native_search|notify}
GET     /api/settings/defaults
GET     /api/settings/arr/{radarr|sonarr}/options
GET     /api/settings/overseerr/options
POST    /api/settings/curator/models {provider?, api_key?, ollama_url?}
```

- PUT takes `{values: {key: value}, resets?: [key]}`. `resets` puts settings back on their built-in default and deletes what was saved, secrets included. A key can't be in both (422). Remove on a connection card sends its keys this way.
- A PUT that changes anything also writes a `settings.change` audit event carrying `{changed: {key: {from, to}}, actor: {via, account_id, client}}`. `changed` covers the changed keys only (secrets record `<redacted>` on both sides, or `cleared` as the new value when the change erases one, long object values are summarised, and a password inside a service address is left out). A setting put back to its default also carries `reset: true`. `via` is `browser` or `api_token`, and `client` is a truncated User-Agent. No client IP is recorded. Read it back with `/api/events/log?scope=settings.change`.
- `test/llm` takes an optional `{values: {…}}` holding only `curator.provider`, `curator.model`, `curator.agent_model`, `curator.api_key` and `curator.openai_base_url`. Those are tested and nothing is saved. 422 for any other key, or for a missing or redacted API key where one is needed. The saved key is never sent.
- `defaults` -> `{key: default}`. Every setting's built-in default, with secrets and private keys left out.
- `arr/{radarr|sonarr}/options` -> `{quality_profiles, root_folders}`.
- `overseerr/options` -> `{users[], default_user_id}`. The instance's accounts for the "request as" dropdown, each with whether it auto-approves films and shows and whether it belongs to a real person. `default_user_id` is the account the API key itself is.
- `curator/models` -> `{provider, models[], availability}`. Models the provider offers. `availability` is `available`, `disabled` (no AI provider) or `unavailable` (the list couldn't be read, so `models` is empty). Blank body fields fall back to saved settings, and a redacted key means "use the saved key". The saved key is used only for the saved provider and server address. With no models, type the model name.

Saving a different `curator.provider` or server address without a new `curator.api_key` clears the saved key. `curator.provider: "plan"` with no plan signed in is a 422.

## Reports and the dashboard

`GET /api/report?window=7|30|90|all` -> `{window, since, first_pick, ever_watched, overall, trend_unit, trend[], per_user[], per_row[], recent[], watch_sync, coverage, runs, requests, top_titles}`. What got watched, from `picks.watched_at`. The default window is 30 days, and each headline figure comes with its previous equal period.

- `trend` follows the window. `trend_unit` is `day` (7 and 30 days), `week` (90 days and all time) or `month` (all time past 52 weeks). Each entry is `{start, watched, finished}`, where `start` is the first day of that bar in the server's time zone (a Monday for weeks).
- `ever_watched` is true once anything has been watched, whatever the window.
- Each `top_titles` entry has `rows`, the names of the rows it was watched from.
- Each `recent` entry's `watched_at` is that person's latest play of the title. A title is listed when a row was credited with it at any time and the latest play is in the window.
- `overall.viewing_share` is `{watched, from_rows, rate}`: the share of titles enabled people watched in the window that a row of theirs was showing.
- `overall.median_days_to_watch` is the middle value of the days from a title joining a person's row to their first watch of it, over titles first watched in the window. A title that left the row and came back counts from its return. Null when there are none.
- `first_pick` is the oldest pick on record (null when there are none). `watched_prev`, `watchers_prev` and every `*_delta` are null unless the previous period is one Shortlist was installed for its whole length.
- `requests.watched_after_sent` counts titles watched after they were sent.
- `requests.old_unwatched` counts titles sent at least 30 days ago that nobody has watched since. It uses the same shifted window as `landing`.
- `overall.bounced` and `overall.dropped` split the picks that were started and abandoned, by how far they got (under 5%, and past it). They come from live playback, so both are 0 until some has been observed.
- Every count comes in a watched and finished pair (`overall.finished`, `landing.finished` and `finished_rate`, and a `finished` on each `per_user`, `per_row` and `trend` entry). `watched` is Plex's own flag, which for a series flips on the first finished episode. `finished` is a film played, or a series with every episode watched. See [Watched vs finished](concepts.md#watched-vs-finished). Sorting uses `watched`.
- `overall.finished` carries no `_prev` or `_delta`.
- `overall.landing` is the one ratio, computed over a matured cohort: picks delivered in the window and at least 30 days old. `per_user` and `per_row` return counts, not rates, sorted by what was watched.
- Each `per_user` entry carries `enabled` (false for someone disabled since). `coverage.users_watched` and its delta count enabled people only.

Shared rows count here too. A title on both a personal and a shared row counts once.

- A shared-row credit needs a play of a title that person could see in the row at the time. Plex's watched flag alone never credits one.
- Un-watching in Plex withdraws a credit only when Plex's flag was the sole evidence. It is gone on the next sync. Credits backed by observed playback, and those older than 30 days, are kept. Nothing is withdrawn for someone whose read came back empty or couldn't be proven complete (an unreadable library that night leaves their credits untouched).
- Progress is the furthest across all sittings and only moves up. The credit stays pinned to the first time they pressed play. Only `recent` goes by the latest play.
- Every figure that counts a watch includes shared rows: `overall.watched`, `finished` and `watchers`, `bounced` and `dropped`, `trend`, `per_user`, `per_row`, `top_titles`, `recent` and `requests.watched_after_sent`. `delivered`, `landing` and `median_days_to_watch` do not.

Other report endpoints:

- `POST /api/report/sync` returns 202 and kicks off a watch-history sync. It re-reads every person's watched set from Plex and writes nothing to it.
- `GET /api/report/deleted-rows` -> `[{slug, picks, first_seen, last_seen}]`. History left behind by rows that no longer exist, biggest first, not windowed.
- `DELETE /api/report/deleted-rows?slug=` -> `{cleared, picks, slugs[]}`. It permanently deletes that history. Omit `slug` to clear every deleted row.
  - Eligibility is recomputed server-side, so naming a live row's slug deletes nothing and returns `cleared: 0`.
  - `picks` in both responses counts shared-row credits too.
  - The record of which Plex collection is which row is kept.
  - Audited as `report.clear_deleted_rows`, splitting the total into `pick_rows` and `shared_watches` with a per-slug count.

## Health, tokens and onboarding

- `GET /api/system/health` -> `{status}`. The only route under `/api/system` that [answers without a login](../guides/security.md#login-and-api-access). It reports liveness only, for Docker's HEALTHCHECK.
- `GET /api/system/api-token` -> `{enabled, created_at, token}`. `GET` also answers `unreadable`, true when the saved token can't be decrypted. Owner only, and the token is revealable. `POST` -> `{token, created_at}` generates or replaces it. `DELETE` -> `{enabled}` revokes it.
- `POST /api/system/uninstall {confirm, dry_run?}` -> `{filters_restored, filters_skipped[], filters_unreachable[], filters_failed[], collections_deleted[], collections_detail[{library, person, title}], rows_disabled, filters_flushed, dry_run, message}`.
  - It switches every row off and clears its schedules, deletes every Shortlist collection, then removes Shortlist's entries from each account's `filterMovies` and `filterTelevision`.
  - Every other condition in a filter stays as it is. A `shortlist_` allow value that was there before Shortlist's first change stays too. A filter that can't be read is left alone and reported in `filters_failed`.
  - `dry_run` previews. The real thing needs the literal string `UNINSTALL` and returns 409 while a run is in flight.
  - No single account can stop it. One that has left this server is reported in `filters_skipped`. One that plex.tv's roster omits but Shortlist's records say is here is in `filters_unreachable` (retry it). One plex.tv refuses is in `filters_failed`. A write plex.tv accepted but that couldn't be verified is still audited, with what was sent. `filters_flushed` is false when Plex may not have applied the restored filters yet.

## Support checks ("Have an issue?")

Read-only diagnostics behind `/issue` in the UI. They change nothing but support mode itself and its audit entries.

Every tool needs the owner session and support mode switched on. The mode is off by default and lapses after 24 hours.

```
GET  /api/support/status -> {enabled, expires_at, seconds_remaining}
POST /api/support/enable
POST /api/support/disable
```

`status` is owner only and works while the mode is off. `enable` switches the checks on for 24h (audited: events scope `support.enable`). `disable` switches them off now.

Everything below also requires the mode to be on, and returns 403 when it is not. Each response carries its own fields plus `text`: a block of at most 76 columns to paste into a bug report, with credentials stripped.

```
GET  /api/support/health -> {checks[{name, ok, detail}], text}
GET  /api/support/title?q= -> {rows[{user, watched_record, viewed_leaf_count, leaf_count, counts_as_watched, cap_pct, delivered[], problem}], flagged[], flagged_detail[], capped, query, text}
GET  /api/support/person/{slug} -> {slug, display_name, enabled, user_type, cold_start, restricted, restriction_profile, muted_rows[], watched_movies, watched_shows, libraries[{section_key, library, titles_known, ever_read, last_full_at, last_incremental_at}], never_read[], error, text}
GET  /api/support/rows -> {rows[{slug, name, enabled, media, size, watched_pct, watched_pct_source, refresh_days, refresh_days_source, idle_hold_days, idle_hold_source, rewatch, unstarted_only}], global_watched_pct, text}
GET  /api/support/row-schedule -> {rows[{slug, refresh_days_source, rebuild_every_days, idle_hold_days, idle_hold_source, last_built_at, oldest_built_at, days_since_built, due, never_built, next_refresh_at}], text}
GET  /api/support/libraries -> {libraries[{key, title, type, items}], error, text}
GET  /api/support/connection -> {users[{user, has_token, read_by_switch, libraries_read[], never_read[]}], problems[], unread[], error, text}
GET  /api/support/read-as?user=&endpoint=&section= -> {status_code, total_size, body, sections[], choices[], text}
GET  /api/support/sharing -> {accounts[{user, shortlist_excludes[], other_conditions[], should_hide[], missing[]}], rows_on_plex[], rows_error, missing_excludes_for[], error, text}
GET  /api/support/surfaces -> {rows[{library, title, label, marked, rating_key, recommended, own_home, shared_home}], owner_label, on_owner_home[], on_owner_shelf[], unlabelled[], error, text}
GET  /api/support/drift -> {ledger_count, plex_count, marked_count, missing_on_plex[], orphans_on_plex[], error, text}
GET  /api/support/pick?user=&title= -> {picks[{row, rank, seed_title, sources, affinity, reason}], past[{title, row, until}], text}
GET  /api/support/missing?user=&title= -> {verdict, in_row, hits[], run_id, text}
GET  /api/support/funnel?user= -> {stages[{pool, pooled, partial, disposition{}}], delivered, run_id, row_user, text}
GET  /api/support/ai?user= -> {provider, model, llm_tokens, by_step{}, error, text}
GET  /api/support/timeline?user= -> {entries[{at_utc, at_local, kind, what}], text}
GET  /api/support/settings-history -> {changes[], last_build_at, change_after_last_build, text}
GET  /api/support/jobs -> {jobs[], failures[], counts{}, failed, text}
GET  /api/support/clocks -> {tz, local_now, utc_now, offset_hours, scheduled[], text}
GET  /api/support/database -> {head, tables_present, tables_expected, missing_tables[], indexes, size_mb, text}
GET  /api/support/config -> {settings[{env, key, env_set, secret, value, has_value}], text}
GET  /api/support/errors -> {lines[], total_matched, log_file, text}
GET  /api/support/runs -> {runs[{id, status, trigger, dry_run, started_at, finished_at, stats, people, failed[{user, error}]}], text}
GET  /api/support/bundle.txt
GET  /api/support/report.zip
GET  /api/support/suggestions -> {people[{slug, display_name, username, enabled}], titles[]}
```

In `row-schedule`, `days_since_built` and `due` count from the oldest copy of the row (`oldest_built_at`).

- `health`: Plex, libraries, tokens, TMDB, AI provider, database, clocks, last run. Each is probed separately.
- `sharing` is measured against the rows that exist on Plex. It reports `rows_error` when that read fails or comes back empty while marked rows exist.
- `surfaces` shows the live Plex promotion flags per row. `own_home` on someone else's row is always a bug. `recommended` on one is the Plex limitation described in [Why you see everyone's rows](concepts.md#why-you-see-everyones-rows-and-the-watching-account).
- `read-as`: `endpoint` is one of `libraries`, `watched-movies`, `watched-shows`, `home-rows`. `section` is validated against the keys the PMS just reported, and a URL can't be supplied. It refuses (409) when a person has no share token and never falls back to the owner's token.
- `person` and `connection` set `error` when plex.tv or Plex could not be read. Without the library list, `never_read` can be short.
- `connection` lists people with no share token in `problems` and people with a library never read in `unread`. `has_token` is null when plex.tv could not be asked.
- `missing` sets `in_row` when every title the search matched is in one of their rows now.
- The last run cell in `health` ignores dry runs, and stays bad until the people and rows of a failed run have been rebuilt.
- `read-as` refuses (400) a watched read of a library of the other kind.
- `pick` lists titles in the person's rows now in `picks`, and titles that have since left them in `past`.
- `funnel` counts the titles the last run recorded. `partial` is true when a source returned more than that.
- `drift` only reports, and reports nothing missing when the Plex read itself failed. `marked_count` counts rows by their invisible title marker.
- `errors`: the newest WARNING and ERROR log lines, redacted.
- `runs`: the last five runs and who failed in each.
- `bundle.txt` is `text/plain`, with every server-wide block in one downloadable file.
- `report.zip` is the bundle plus every log file, redacted, as one attachment.
- `suggestions` is type-ahead for the inputs above. Owner only, never part of a report.

### What a report masks

A report masks credentials, e-mail addresses, IP addresses and this server's machine id in its body, in every quoted exception and in every log file inside `report.zip`. A URL keeps only its scheme and port (`https://<host>:32400`). It can miss things, so read a report before posting it.

### Names in a report

The report prints each account's Plex username and slug (the `shortlist_<slug>` label on Plex). A username that is an e-mail address shows as `<email>`, but its slug still spells it out. Replace them before posting if you don't want them public. The report body prints no nicknames or friendly names. The log files in `report.zip` are not filtered for names, and can contain nicknames through row titles.
