# Watching-account transfer: replicating a watch history exactly

Status: shipped. Covers "move my watching to a second account" so the target matches the source's watch
state. Code: `shortlist/engine/watch_replica.py` (the plan), `PlexClient.read_watch_state` /
`apply_watch_op` (the PMS half, `engine/clients/plex_pms.py`), `shortlist/server/services/watching_account.py`
(snapshot, apply, verify, undo), migration `0082_watch_state_snapshots.py`, and the `/transfer` + `/undo`
endpoints in `server/api/watching_account.py`. Companion: [watch-signals-design.md](watch-signals-design.md)
(what each Plex read returns). This doc is about the write direction.

Every number and API claim below was probed against a large production server (PMS 1.43.3.10896) on
2026-08-25: read probes with the admin token, write probes on a purpose-made Home user with every write
undone afterwards.

---

## 1. The bug the design fixes

The old transfer copied `watched_titles` rows and called `plex.scrobble_as(row.rating_key, ...)` for each.
For a show, `row.rating_key` is the show's key, and `/:/scrobble` on a show key marks every episode watched.

Measured on the owner's own account (the account this feature exists to move):

|                                                |       |
| ---------------------------------------------- | ----- |
| watched shows                                  | 535   |
| fully watched                                  | 193   |
| partially watched                              | 342   |
| partial shows with zero completed episodes     | 63    |
| watched episodes                               | 9,582 |
| episodes in progress (`viewOffset > 0`)        | 267   |
| watched movies                                 | 1,073 |
| movies started and never finished              | 72    |
| movies with `viewCount > 1`                    | 169   |

So the old transfer marked 342 shows complete when they were not (63 with no finished episode) and dropped
267 part-watched episodes, 72 part-watched films and 169 rewatch counts. It also corrupted Shortlist's own
copy: the next watch sync read the target back as `1100/1100` and overwrote the correct counts.

**The source account is never written to.** The copy reads the source and only scrobbles with the target's
server token. This stays true. The UI says so, because fear of losing a history is why people decline.

**Why the cache cannot be fixed in place.** `watched_titles` is built from `?unwatched=0`, which is
completions-only and show-level. It stores `viewed_leaf_count` / `leaf_count` (how many episodes, never
which). The source of truth had to change.

---

## 2. What the server actually does

Each of these has a recorded fixture (plex-safety rule 11).

### Writes

| Call                                                   | Result                                                                                                       |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| `/:/scrobble?key=<episode>`                            | show goes to 1/35, not 35/35. Per-episode replication works.                                                 |
| `/:/scrobble` twice on one movie                       | `viewCount` 1 → 2. Rewatch counts are replicable. Three back-to-back scrobbles in 28 ms gave 3: no pacing.   |
| `/:/progress?key=&identifier=&time=<ms>&state=stopped` | sets `viewOffset` exactly with the target's own server token, leaving `viewCount` unset.                     |
| `/:/unscrobble?key=`                                   | clears it. Undo works.                                                                                       |
| any of the above                                       | `lastViewedAt` is stamped now. No API accepts a date.                                                        |
| a ratingKey the account cannot see                     | HTTP 404, which `scrobble_as` treats as skip, not raise.                                                     |

Writes used the target's own server token, minted through the same plex.tv switch-then-exchange path as
`PlexTvClient.home_user_server_token`.

**`/:/progress?time=0` does not clear a view offset.** Only `/:/unscrobble` does, and it also zeroes the view
count. Clearing an offset is therefore a full reset; any count still wanted is rebuilt from zero afterwards.

**Unscrobbling an episode does not clear its show.** The show row keeps its own `viewCount`/`lastViewedAt`
until the show key is unscrobbled too, so it still appears in `?type=2&unwatched=0` reading 0/35. Two
consequences:

- Undo must clear the show key as well as the episodes, or a rolled-back transfer leaves every touched show
  flagged watched-with-nothing-watched.
- A show reading `unwatched=0` does not mean any episode was completed. 63 shows on the owner's account read
  `0/leafCount` (Bob's Burgers at 0/313). The write plan treats `viewedLeafCount == 0` as "write nothing at
  show level" and falls through to the per-episode and in-progress passes.

**Scrobbles write nothing to the play-history log.** `/status/sessions/history/all` held 0 rows before and
after 31 scrobbles, and still 0 minutes later. So no suppression window or history deletion is needed. This
is a PMS behaviour nothing else in the code would notice changing. It has a recorded
fixture (`tests/fixtures/pms_history_after_scrobble_empty.xml.txt`) and `scripts/recheck_pms_assumptions.py` re-measures the PMS behaviours against a throwaway Home
account and exits non-zero if any changed. Re-run it on any Plex version bump; the owner's Plex auto-updates,
so the version can move with no deploy.

Throughput: about 2 ms per scrobble on-host. The whole ~11,000-write transfer is a couple of minutes of PMS
time at most.

### Reads

| Call                                            | Result                                                                                         |
| ----------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `/library/sections/{k}/all?type=4&unwatched=0`  | every watched episode in one paged read; all 9,582 carry `grandparentRatingKey`.               |
| `/library/sections/{k}/all?type=4&viewOffset>0` | in-progress episodes. The `viewOffset>` filter is honoured (unlike `lastViewedAt>=`).          |
| `/library/sections/{k}/all?type=1&viewOffset>0` | in-progress movies.                                                                            |
| `/status/sessions/history/all?accountID=`       | exact per-account totals.                                                                      |

`grandparentRatingKey` matters: the history log has only `grandparentKey` as a path, which has to be parsed.

### Impossible

Backdating. No date parameter exists on `/:/scrobble`, `/:/progress` or `/:/timeline`. The only mechanism is
writing Plex's own SQLite, which Shortlist cannot reach and which is unsafe against a running server. The UI
says so rather than implying otherwise.

---

## 3. Design

### 3.1 Two reads, two consumers

**Read A: the source's current state.** Four paged reads with the source's token (the admin token, since the
source is the owner unless the picker says otherwise):

- movies, `type=1&unwatched=0`: `ratingKey`, `viewCount`, `lastViewedAt`
- movies, `type=1&viewOffset>0`: `ratingKey`, `viewOffset`, `duration`
- episodes, `type=4&unwatched=0`: `ratingKey`, `grandparentRatingKey`, `viewCount`, `lastViewedAt`
- episodes, `type=4&viewOffset>0`: `ratingKey`, `viewOffset`, `duration`

This is what gets written to Plex. It is authoritative for what is watched and the only source that knows
about partials.

**Read B: the source's play log**, `accountID=<source>`, no `since`, paged. It is copied into Shortlist as the
target's `watch_events`. It is the only source of true dates and per-episode play history, and since
scrobbles write no history rows, the only dated history the new account will ever have.

### 3.2 What gets written to Plex

**Never a show key or a season key. Only leaves: episodes and movies.**

| Source state                      | Write                                           |
| --------------------------------- | ----------------------------------------------- |
| episode watched                   | one `/:/scrobble` per its own `viewCount`       |
| episode in progress               | `/:/progress` with its `viewOffset`             |
| movie watched                     | one `/:/scrobble` per its own `viewCount`       |
| movie in progress, never finished | `/:/progress` with its `viewOffset`             |
| movie watched and in progress     | scrobble to `viewCount`, then `/:/progress`     |
| show, at any level                | nothing: the show row follows from its episodes |

The last two rows are measured: `viewCount 1` + `viewOffset 490509` replicated exactly, in that order.

#### Why no show key

Scrobbling a show key marks every episode (47/47 for a 47-episode show) but leaves the show's own `viewCount`
unset, and `?type=2&unwatched=0` filters on exactly that. The show is 47/47 and absent from the section read
Shortlist's own watch cache is built from (`plex_pms.watched_titles`). Scrobbling the 47 episodes instead
reproduces the source: `viewedLeafCount` 47/47, show `viewCount` set, present in the section read. Cost: 47
writes in 0.46 s. Across the owner's account the shortcut would have saved 4,167 writes (about eight
seconds) for a class of silent mismatch.

Season-key collapsing was modelled and came out worse (820 writes vs 625 on a 40-show sample), because
partial shows are scattered viewing (18 of 802 Simpsons episodes).

**Per-episode `viewCount` matters.** A source show row reading `viewCount 56` against `viewedLeafCount 47`
means nine rewatched episodes. One scrobble per episode gives 47; replicating each episode's own
`viewCount` gives 56.

Estimated total for the owner's account: about 11,000 writes (9,582 watched episodes plus rewatches, 267
episode offsets, 1,073 movies plus ~200 rewatches, 72 movie offsets).

#### Existing damage

A show marked watched at show level is invisible to `watched_titles`. Any account the old transfer scrobbled
has shows Plex reports complete and Shortlist cannot see, so its picks still offer titles it has
"finished". Mirroring (§3.2a) repairs them on the next run.

### 3.2a Mirror, not merge, and the snapshot that makes it safe

The transfer mirrors: the target ends up matching the source, which means clearing state the source does not
have, not only adding state it does (owner decision).

Add-only cannot meet the goal. The old transfer marks all 1,100 episodes of One Piece; a new add-only run
scrobbles the 400 really watched, those are already marked, and the other 700 stay marked for ever.

So the write plan has a fourth category: anything watched or in-progress on the target that is not on the
source is `/:/unscrobble`d, and any offset the source does not have is cleared.

**This is the only destructive path in the feature, so it takes a snapshot first**, per plex-safety rule 2's
reasoning. Before the first write, the target's complete state (every watched movie and episode with its
`viewCount`, every `viewOffset`) is persisted. Undo restores from it exactly.

Guards:

- **Dry run lists what would be un-marked, by title**, not a count. "This will remove 412 watches from that
  account" is the sentence someone needs before they agree.
- The confirmation names the account and the number of removals. It is the one screen in this feature whose
  copy must say plainly that something gets deleted.
- A removal count over 20 is almost never someone's own viewing, so the preview says the count is old damage
  instead of leaving a wall of removals to read as destruction.

### 3.3 Order

Writes are sorted ascending by the source's original timestamp, oldest play first. Plex stamps everything
now, so absolute dates are lost either way, but Continue Watching and "recently watched" sort by
`lastViewedAt`, so the target's relative order matches the source's.

### 3.4 What gets written to Shortlist

- `watched_titles` for the target, with correct per-show counts, plus `source_viewed_at` from the source's
  `lastViewedAt`.
- `watch_events` for the target: the source's play-log rows remapped to the target's `plex_account_id`, with
  `history_key = f"transfer:{target_account}:{original_key}"` (the column is unique and nullable; the
  namespaced key makes re-runs idempotent) and `source='transfer'`.
- When the play log has no row for a title (it does not reach back far, and a bulk "mark as watched" writes
  none), the date comes from the leaf read's own `lastViewedAt`: a weaker fact (the latest view, not each
  play), recorded as one row per title. Without it `source_viewed_at` stays NULL and every replicated title
  reads as watched today, which is what that column exists to prevent (`TestDatesWhenThereIsNoPlayLog`).
- `_copy_play_events` chunks its `IN (…)` lookups. One unbounded list exceeds SQLite's 32,766 variable limit
  on a large account.
- `source='transfer'` rows are exempt from the 90-day `watch_events` retention prune
  (`run_persistence.py`), since they describe watches far older than the window and are the only carrier of
  the true dates.

**Copied events are excluded from pick attribution.** They are real watches for recommendation purposes
(recency, seeds, the already-watched filter) but not this person pressing play on a Shortlist row. Counting
them mints credits for rows that did nothing, inflates `row_effectiveness`, and through
`_CreditInputs.observed` makes those credits impossible to withdraw. The filter is `source != 'transfer'` in
`watch_events.py`, and the test asserts the outcome, not only that rows carry the marker.

### 3.5 A durable job

The transfer runs on the durable queue (`jobs.py` catalog: `watching_account.transfer`,
`watching_account.undo`), not inside the HTTP request, because progress reporting, resumability (plex-safety
rule 6), the audit record and the undo payload belong there, and the read side is the slow half.

Resumability: the job records the keys it has written and a replay skips them. Idempotent by construction
except `viewCount` (repeated scrobbles increment), so the rewatch loop records its per-title progress rather
than re-deriving it.

### 3.6 Verify, and undo

**Verify** runs at the end (`_verify`): re-read the target with the same four reads and diff against the
source. Report matched / missing / unreachable, with reasons ("in a library this account is not shared").
It compares leaves, never show rows (a show row is derived state and can read 47/47 while missing from the
show-level query). Show totals are aggregated from the episode read by `grandparentRatingKey`. This keeps
verify independent of the write path.

A target in a library it cannot see resolves to `unreachable` in verify (the key returns a clean 404), not to
a failure.

**Undo** is the second job kind. It restores from the §3.2a snapshot rather than walking back a list of
writes: "put the account back how it was", not "un-do what I added", which would leave a third state that
never existed once the transfer can also remove things. Undo also unscrobbles the show key for every show it
touched (§2). The snapshot id is reachable from the snapshots listing (`GET /snapshots`), so a timed-out
request still leaves a way back.

### 3.7 Dry run and audit

`dry_run` logs the full would-be diff per title (rule 8). The audit event records intent and outcome,
including per-category write counts (rule 10).

---

## 4. Deliberately not doing

- **Backdating Plex.** Impossible without writing Plex's database.
- **Season-key collapsing.** Measured, worse (§3.2).
- **Keeping the two accounts in step afterwards** (re-copying later plays). Out of scope; "mirror" in §3.2a
  means one run making the target match the source, not ongoing sync.
- **Transferring ratings.** `userRating` is per-token and readable, but it is a separate promise.
- **Any write to the source account.** Ever.
- **Proactively detecting accounts damaged by the old transfer** and offering the repair unprompted. It would
  mean reading every watching account's show rows for the 0/N shape on a schedule. Undecided.

---

## 5. Testing

- Unit: the write-plan builder is pure (source state and target state in, ordered write list out). Every cell
  of the §3.2 matrix has a case, including show with zero completed episodes, movie both watched and in
  progress, and a target already scrobbled by the old transfer, whose spurious episodes must appear as
  removals.
- Property: plan → apply → re-read → plan again is a fixed point, and the second plan is empty.
- Undo: snapshot → mirror → undo → re-read equals the snapshot exactly, including `viewCount` and offsets.
- A target with its own watches the source lacks: they appear as removals, in the dry-run listing by title,
  and undo brings every one back.
- Fixtures (rule 11): recorded responses for each §2 shape, including the empty history log after a
  scrobble.
- `fake_plex` has per-episode watch state and `viewOffset`, and ignores `time=0` the way the server does
  (`TestClearingAnOffsetIsAFullReset` in `tests/unit/test_watch_replica.py`). A fake easier than the real
  server hid the offset bug below; a fake may never be easier.
- e2e: transfer against the fake, then assert a partially-watched show is still partial.

---

## 6. Rollout

Shipped with no feature flag: no `scrobble` flag exists in `shortlist/` (the word appears only as the Plex
endpoint and `scrobble_as`). The UI's preview gate comes before an apply (§9). The recorded rollout was a dry run,
then a live run against a test Home user (verify green, undo, confirm clean), then the wizard.

---

## 7. Open

- Not observed: a target with narrower library sharing than the source end to end (the failure mode, a clean
  404, is understood).
- Scale beyond the one live run (~11,000 writes) has been seen once, not repeatedly.
- Accounts damaged by the old transfer are not detected proactively (§4).

## 8. What was verified

Everything in §2 and §3.2 was exercised against the test Home user with its own server token and undone
afterwards with the account re-read to confirm it was clean. The read shapes in §1 and §3.1 come from the
live server with the admin token. Not verified: see §7.

## 9. Built vs. not built

Built and tested: the write plan and its ordering, the four reads and three write verbs, mirroring with
removals, snapshot and undo, verify, copied play events with their date fallback, `source_viewed_at`
stamping, the two durable job kinds, the pending-undo listing, `fake_plex` per-episode state, and the UI's
preview gate. Not built: keeping the two accounts in step afterwards (§4).

**Source picker.**

The page offers "Copy the history from" whenever there is more than one candidate, defaulting to the owner
and sending no `from_user_id` in that case (the server owns who the owner is). The target stays restricted to
Home users at both layers. It exists because an owner may watch on a shared account, so copying from the
admin account would replicate an empty history over a real one.

Copy rules for the page:

- Every sentence names the account the run actually read from, second person only when that is the owner.
- Before the write, the name comes from the live selection (the preview panel is cleared whenever either end
  changes). After it, from a captured `reportedFrom` label, because the result describes a response that
  already came back. The label, not the id, so an account that leaves the list cannot resolve back to
  "yours". Deriving it live made the "now matches <account>" sentence follow the selection, claiming a match
  for an account verify never read (`_verify` compares the target against the source).
- The selection is derived from the current options each render, never reconciled in an effect: `users`
  refetches, and a stored id for an account that dropped out would leave a blank `<select>` while the request
  still carried `from_user_id`.
- Preview staleness keys on the (source, target) pair, not the target alone, so a preview measured against
  one source cannot authorise a real run that reads another.

---

## 10. The live run

Owner (10,948 watched leaves) → a test Home user through the real HTTP API, verified by reading Plex
directly afterwards. Result: 10,713 planned and applied, 0 unreachable, 0 verify mismatches, 10,948 dates
carried, 0 leaves on one side only, 0 differing view counts or positions, the owner's account unchanged, and
undo restored the target exactly.

The first run failed two ways nothing else had caught (3,288 tests passing):

1. `/:/progress?time=0` does not clear an offset (§2). The undo reported 11,004 applied and left 293 items
   part-watched. Pinned by `TestClearingAnOffsetIsAFullReset`.
2. The play log carried no dates (`events_copied` was 0), so replicated titles read as watched today. Fixed by
   the `lastViewedAt` fallback in §3.4. Pinned by `TestDatesWhenThereIsNoPlayLog`.

---

## 11. What the review found that the live run did not

An Architecture Review of the finished diff then found three HIGH issues the live run missed. Each is a shape
to recognise again:

- **The snapshot was not durable.** `_snapshot` only flushed, and the caller's transaction committed after all
  ~11,000 Plex writes. Anything raising in between rolled the snapshot back while the writes stayed on Plex;
  the retry then found the plan converged and took no snapshot, so the un-marked watches were gone with no
  record. Now `take_snapshot` commits in its own transaction before the first write and reuses an existing
  un-restored snapshot for the same job, so a retry points at the true "before".
- **Undo dropped view offsets.** `SET_OFFSET` was decided against the offset as read, before the plan ran, but
  the reset above it (`/:/unscrobble`) zeroes the offset. An item being reset whose offsets already agreed got
  no reposition. The comparison now uses the offset the target will have after any reset. Every earlier test
  had a source offset of 0, which is why none caught it.
- **Copied events were never excluded from attribution** (§3.4). The design said the filter existed before it
  did.

Also fixed: a real mirror could run with no preview (the block keyed on `removals > 0`), and an
acknowledgement survived a change of target; the service-level fake modelled un-scrobble as clearing one
field; a show whose episodes were all removed kept its own `viewCount` and went invisible to
`watched_titles`.

Lesson: the live run proved the feature works and the review found the ways it fails. Neither substitutes for
the other.
