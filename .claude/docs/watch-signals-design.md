# Watch signals: what Plex will tell us

Status: shipped (migration 0076, `watch_events` and `watch_sessions`). Covers: the three watch signals, why the
history log is not a slow session poller, and the delivery-membership invariant in §5 that code cites. Facts in
§1-§3 were probed against a large production server (PMS 1.43.3.10793, 46 users) with the admin token. Numbers
are that server's.

## 1. What the library sweep reads, and what it cannot say

`ShareTokenWatchSource` reads `/library/sections/{key}/all?unwatched=0` per user per section, as that user, via
their own share token (`PlexClient.watched_titles`). It yields Plex's binary watched flag plus `lastViewedAt`, and
for shows `viewedLeafCount`/`leafCount`. Cost: one paged read per (user, section), 46 users x 2 sections.

Four limits matter for attribution:

- **Completions only.** `unwatched=0` filters to `viewCount>0`, and a film's `viewCount` does not move until
  roughly 90% played. Someone who watches 20% of a film is invisible.
- **One timestamp per title, and it is the LATEST.** A rewatch overwrites `lastViewedAt`.
- **Show-level only.** We learn how many episodes are watched, never which or when.
- **No incremental filter.** `lastViewedAt>=` is silently ignored by this PMS, so the read sorts newest-first and
  stops early.

## 2. What the server offers

### A. `/status/sessions/history/all`: a durable play log

- Open: how long the PMS keeps this log, and whether it prunes, was not established. Shortlist copies the entries
  it needs into `watch_events` (§6).
- Per entry: `historyKey`, `ratingKey`, `key`, `librarySectionID`, `type`, `title`, `viewedAt` (unix),
  `accountID`, `deviceID`. Episodes add `grandparentKey`, `parentKey`, `index`, `parentIndex`,
  `grandparentTitle`.
- **No `duration`, no `viewOffset`, no `viewCount`.** It says that a play happened and when.
- Episodes carry `grandparentKey="/library/metadata/592373"` but **no `grandparentRatingKey`**; the show's key is
  parsed out of that path.
- `accountID=` filtering and `sort=viewedAt:asc|desc` work. **`viewedAt>` works**, which the library read does
  not honour.
- **Pagination needs BOTH `X-Plex-Container-Start` and `X-Plex-Container-Size`.** Size alone is ignored and the
  server returns all 101,604 rows.
- Volume for the whole server: 102 entries in 24h, 474 in 7d, 2,049 in 30d. An incremental read is one small call.
- **Identity is solved here.** 44 of the 45 accounts in the last 30 days map directly to
  `users.plex_account_id` (the plex.tv account id, not a display name, which is what disqualified Tautulli). The
  admin token sees every user's history, so one call replaces 92 paged per-user reads.
- **It records completions, not starts.** An item played to 73% (`viewOffset=1988015` of `duration=2717172`, no
  `viewCount`) had no history entry.
- **Near-duplicates occur**: the same ratingKey for the same account seconds apart (139s observed; also two
  identical rows at the same second on one device). `historyKey` is unique per row and is the dedupe key.
- Managed/Home users appear under their own `accountID` and credit normally. Ids that match no user row occur: `1`
  (Plex's local owner alias) and a removed share. The ingest maps `1` to the owner only through
  `watch_identity.verified_owner_account_id` (the owner recorded at verified setup). Never map `1` by guesswork:
  mis-attributing credits the wrong person, which is worse than the alternative (an unknown id credits nobody).

### B. `/status/sessions`: live state, the only place partials exist

- Per session: full metadata, `viewOffset`, `duration`, `sessionKey`, `<User id title>`, `<Player state ...>`.
- **`<User id>` is the plex.tv account id.**
- Ephemeral. A play that starts and stops between two reads leaves no trace here or anywhere else.

### C. The PMS notification websocket: live playback, pushed, no Plex Pass

`GET /:/websockets/notifications?X-Plex-Token=...` returns `101 Switching Protocols` and then pushes events
(this is what Tautulli uses; polling `/status/sessions` is its fallback). A `playing` event
(`PlaySessionStateNotification`) carries `sessionKey`, `clientIdentifier`, `ratingKey`, `key`, `viewOffset`,
`state` (`playing`/`paused`/`stopped`/`buffering`), `playQueueID`, `playQueueItemID`, `guid`.

- `viewOffset` is the live position: **the only place a partial play exists.**
- **There is no user in the event.** Identity comes from correlating `sessionKey` against `/status/sessions`.
  Resolve it on the first PLAYING event, never on a stop (a session can leave `/status/sessions` before a stop
  is seen). That correlation is why Tautulli keeps its own database.
- No Plex Pass, no plex.tv round trip, same admin token. Polling adds an always-on loop and still misses short
  plays between reads; Plex Pass webhooks depend on a subscription and on an `Account.id` whose semantics are
  documented inconsistently.
- Lossy while Shortlist is down; the history log is the backstop. Open: whether a `playing` event can arrive for
  a session `/status/sessions` no longer lists.

Measurements behind the implementation are in `shortlist/server/services/watch_stream.py`.

## 3. Why the history log is not "the session poller, polled less often"

- **The history log is a ledger.** Reading it less often costs latency and nothing else. Catch-up is idempotent,
  and our own downtime costs nothing.
- **Sessions are a window.** The read interval is the data-loss rate. A 20-minute play that starts and ends
  between two polls never existed as far as we are concerned.

They carry different facts, so no polling rate reconciles them: the history log never reports a 20% abandon.

## 4. Architecture

Three sources, one reconcile. Each answers something the others cannot.

1. **Library sweep.** Truth for "has this person watched X". Self-healing and complete: it catches bulk marks,
   manual "mark as watched", and anything that happened while the other sources were down. The backstop.
2. **History log** (`server/services/watch_events.py`). One admin-token call per sweep: `viewedAt>` the stored
   cursor (`settings` key `sync.history_cursor`), paginated with both container params, deduped on `historyKey`
   into `watch_events`. It gives an exact timestamp per play, per-episode granularity, immunity to our downtime,
   and one call for the server.
3. **Live starts via the websocket** (`server/services/watch_stream.py`). Holds the notification socket open,
   resolves identity on the first PLAYING event and writes `watch_sessions` rows (a span, not a point, so not
   folded into `watch_events`). It is the only thing that sees a 20% start. The cost is a long-lived connection
   and storing what people watch live, a real step up in what a privacy-focused tool knows about its users.

## 5. What this does to the reconcile (the invariant)

Attribution asks a historical question: **credit the pick if there is a watch event at time T where the title was
in one of their rows at T.** (An earlier rule needed a snapshot of each person's live rows taken before the run
rebuilt them, because by reconcile time the row had already dropped the title because it was watched.)

"In their row at T" is answered by `row_delivery_snapshots` (migration 0102), independent of disposable `runs`
and `run_shared_rows`. Each confirmed per-library result records the actual delivery time, exact typed titles,
and the end of its interval; shared rows also preserve audience and mutes. Personal snapshots reference retained
picks after validating person, row, library and title identity. Empty deliveries and confirmed removals end prior
membership. Dry runs and omitted or failed writes do not replace it. Run enqueue time is never delivery evidence.

Clearing or pruning run history leaves current membership and attribution intact. Closed intervals are retained
for the watch-event horizon; current intervals remain until replaced or removed. Late events use the interval at
playback time, with current enabled-row and delivery-ledger guards still refusing rows that have been removed
entirely. Current picks, carry-forward and artwork previews use the independent current intervals too; a
historical run link may be absent.

The migration only backfills trustworthy linked delivery evidence. Already detached picks cannot reconstruct it.
If a legacy write has neither a delivery clock nor an execution clock, its row/library history is refused until a
new actual delivery establishes membership; queued runs may overlap, so their enqueue timestamps cannot establish
replacement order.

## 6. Data model

`watch_events` (`server/db/models.py: WatchEvent`): `plex_account_id` (indexed, joins `users.plex_account_id`, not
a foreign key so an event for an account with no user row yet is kept), `rating_key`, `show_rating_key` (episodes:
parsed from `grandparentKey`; over 30 days of real history 46 of 78 pick matches were reachable only through it),
`media_type`, `viewed_at` (indexed), `source`, `history_key` (unique dedupe key). `run_persistence.prune_runs` deletes events older than the longer of `runs.retention` and
`WATCH_RETENTION_MONTHS` (6), at 30 days a month, except `source='transfer'` rows.

## 7. Rollout

Superseded: sources 1-3 shipped, and attribution uses the event-based rule in §5.

## 8. Open questions

- Open: does the history log get an entry when a title is marked watched without playback? Only the
  `/:/scrobble` case is recorded (it adds none, `watching-account-transfer-design.md`). The code
  (`server/services/watch_events.py:ingest_play_history`) reads the log and cannot answer it.
- Open: does a `playing` event ever arrive for a session `/status/sessions` no longer lists? No code handles it
  specially and none of it was probed.
