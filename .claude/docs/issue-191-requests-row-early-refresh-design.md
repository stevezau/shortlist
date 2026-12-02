# Issue #191: update a "Your requests" row soon after a request lands

Status: shipped in v1.16.0. Covers: the Overseerr poll that starts an early, scoped run for a requests row
(`shortlist/server/services/request_landings.py`, job registered in `server/scheduler.py`).

## Intent

A person asks for a title in Overseerr. It lands on Plex, Overseerr says "available", and their "Your requests"
row does not show it until the row's next schedule (nightly 03:30 by default), up to ~24h later. To them the
request looks missed. The row should update soon after Overseerr completes the request, stay private, and keep
dropping titles they have already watched.

## Owner decisions

- **Poll Overseerr**, not a webhook.
- The per-row switch is **on by default**, existing requests rows included (migration 0116,
  `collections.requests_early_refresh`).
- **No state table.** What each request still needs is derived from the `runs` and `run_users` tables.
- **No Plex check in the poll.** The run's own verdict decides.
- **The run itself is not modified.** The trigger calls the same `run_service.start_run` the scheduler calls. There
  is no `request_landed` special case in the pipeline, including no skipping of shelf ordering. All new code
  decides *when* to start that run. If early runs prove too costly, that is a separate decision.
- **No settings.** The poll is a fixed 5-minute cron and the gap is a fixed 60 minutes (`MIN_GAP`).

## Facts it rests on

- A row runs only when its own cron fires, or the owner presses Run. New rows default to `30 3 * * *`
  (`server/catalogs/templates.py`).
- A requests row (`RowSpec.requests_row`) is built from the request ledger (`requests_row.collect_requests`, then
  `build_requests_picks`). It needs no seeds, TMDB or AI, but still reads the person's watch history. A title
  shows when it is in the row's Plex libraries, its season landed, it is unwatched, it landed within
  `requests_window_days`, and the person's restrictions allow it.
- A scoped run already exists: `run_service.start_run(trigger, dry_run, user_ids, collection_ids)`. So privacy
  ordering (plex-safety rule 1), first-row early excludes, remove-on-empty gated on a complete ledger, and the
  watched filter all come with it unchanged.
- Runs are serialised by one asyncio lock. A second run waits; identical requests make two runs.
- **A run's fixed cost is large on a big server.** On a 58-account server one run spent: history read 33s, library
  index 15s, filters 3s, promoting 14s, **shelf ordering ~3 min**, finish 30s. A one-person, one-title run costs
  4-5 min of Plex/plex.tv activity, and the nightly run holds the lock 1.5-2.3h. That cost drives the batching.

Overseerr facts (read from seerr-team/seerr `develop`):

- `GET /api/v1/request?filter=completed&sort=modified&take=N` returns COMPLETED requests, newest `updatedAt`
  first. `filter=available` adds "media status AVAILABLE"; `completed` does not, so it also returns DELETED media.
  Shortlist must still check Plex.
- A request turns COMPLETED when its media (movie) or all requested seasons (show) become AVAILABLE or DELETED
  (`MediaSubscriber.ts`). A three-season request completes only when the third lands.
- AVAILABLE usually comes from Overseerr's Plex "recently added" scan (every 5 min by default). Its daily
  Radarr/Sonarr scans (04:00/04:30) can set AVAILABLE from the Arr's `hasFile` alone, before Plex has indexed the
  file (`baseScanner.ts`). The row's libraries can also differ from what Overseerr scans. So "completed" can come
  before "in this person's library".
- Overseerr has a single webhook slot, which is why the webhook approach was rejected. It would also need a new
  inbound endpoint, lose events while Shortlist restarts (Watchtower recreates at 05:30), and its payload has no
  Plex account ID.

## Non-goals and anti-goals

- Requests made only through the owner's own tag pattern in Radarr/Sonarr (no Overseerr) keep updating on the
  row's schedule. A show request that lands one season at a time updates when Overseerr completes the request.
- A run per landed title. A burst of 40 completions must not become 40 runs.
- Early updates that crowd out or delay the nightly run.
- A title attributed to the wrong person. Identity is the row's own resolution (`seerr_identity`,
  `seerr_request_title` in `engine/requests_row.py`), never a name or email match from Overseerr's payload.
- A loop: a title the run legitimately leaves out (watched, hidden by restrictions, past row size) must not
  trigger a run on every poll.
- Removing anyone's row because a poll failed.

## Design

### 1. The switch

Per requests row: "Update as soon as a request lands" in the requests-row editor
(`web/src/components/rows/row-kind-settings.tsx`). The poll job is always registered; a tick does nothing unless
Overseerr is configured and an enabled requests row has the switch on.

### 2. Each poll tick (`request_landings.tick`)

1. Read `SeerrClient.recently_completed(since)` for a 24h `LOOKBACK`.
2. Resolve each requester with the ledger's own resolution: an account the owner chose
   (`UserProfile.seerr_user_id`), else Overseerr `plexId` = `users.plex_account_id`. An Overseerr id two people
   claim, the **Request as** account, and unmatched accounts are skipped.
3. Pair each completed request with every enabled requests row (switch on) whose audience includes the person
   (`rotating_users`) and whose libraries cover the title's media type. The unit is **(request, row, person)**,
   keyed by Overseerr **request id**, never media id. Anyone a run would not build (disabled, paused, parental
   profile, pause all) is owed nothing, since no run could settle it and each poll would start another empty one.
4. `still_owed` drops entries already dealt with, judged from `runs` alone. A run covers an entry when it matches
   this instance's mode (an owner's manual dry run in live mode settles nothing), started after the request
   completed, and its stored `scope` names both the row and the person. An entry is settled by a covering run
   that is still queued or running, that left the title out for a reason that will not change, or by a failed
   early run (the nightly will try again); and by `MAX_EARLY_RUNS` (3) early runs having already tried. A run
   that left the title out only because it was not on Plex yet or its season had not landed
   (`WAITING_VERDICTS`: `not_on_plex`, `season_not_landed`, read from the run's trace) leaves it owed, so a later
   early run can add it. A run with no `scope` covers nothing.

### 3. Load and batching (`should_start`)

One batched run at a time, rate-limited, never in the nightly's way. The poll starts nothing unless all hold:

- **Nothing else is queued or running** (a triggered one, the nightly, or a manual one). Owed items carry over.
- **At most one early run per `MIN_GAP` (60 min).** Worst case is 24 early runs a day.
- **Settle, then go:** nothing new completed for `SETTLE_MIN` (10 min), or the oldest owed item has waited
  `MAX_WAIT_MIN` (30 min). A burst (a season pack) collects into one run; a steady stream cannot hold it off
  for ever.
- **Not when the schedule is close:** if every owed row's own cron fires within the min gap, start nothing; that
  run picks the titles up. A blank or invalid schedule never counts as due.

All owed pairs go into a single `start_run(trigger="request_landed", user_ids=[...], collection_ids=[...])`, so the
fixed cost is paid once for 1 person or 40. Overseerr unreachable means no run that tick: logged, retried next
tick. A failed triggered run is not retried early.

### 4. The run itself

The ordinary pipeline, scoped. Privacy ordering, first-row early excludes, the watched filter, readiness and
remove-on-empty (only on a complete ledger read) behave exactly as at night. A triggered run can therefore also
*remove* a person's row if everything in it was watched; that is the existing rule.

### 5. Visibility

- An `events` row (`requests.landed`) per tick that started a run, with the run id and the counts of people and
  requests. Idle ticks write nothing.
- The Runs list shows trigger `request_landed` as "A request landed" (`web/src/lib/format.ts`).

### 6. Safety

- Safe mode (`SHORTLIST_DRY_RUN`) forces the triggered run to a dry run, and `still_owed` compares against the
  instance's own run mode, so dry runs do not loop either.
- The poll never writes to Plex or Overseerr. It reads Overseerr and starts an ordinary run.
- It maps an Overseerr requester to a person (identity) and starts Plex writes, so Architecture Review applies.
