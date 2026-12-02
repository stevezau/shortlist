# Runs, Jobs, and Convergence — design

Status: shipped. Covers the durable job queue, converge/reconcile, and the register of every state change and
whether it reaches Plex (§12). Code comments cite sections by number.

---

## 1. The problem

Shortlist used to apply changes imperatively to the users in tonight's run, and nothing reconciled anything
else. Collections ended up with stale promotion flags, for example:

- Shared users' rows sat on the OWNER's Home (`_promote_one` wrote `home=spec.show_home` for every user).
- A `user.disable.cleanup` logged removals, yet the collections existed (fire-and-forget, no retry).
- Managed users' rows would land on the owner's Home. Plex: `promotedToOwnHome` "applies to the server owner";
  `promotedToSharedHome` "applies to all shared users, including managed users".

Nothing ever cleared a promotion flag except just before deleting a collection. Frozen-state cases that leave
stale flags: user paused, disabled, restricted, `paused_all`, not selected in a scoped run, run raised or
cancelled, no active rows, a filter write failed, a collection in a library no row targets, promote raising
part-way, dry run.

### 1.1 The real-time gap

Collections are handled eagerly on mutation. Share filters are written only by runs and jobs, so before
`privacy.sync` existed:

1. A new account that gains access had no excludes until the next run and saw everyone's row on Shared Home
   for up to ~24h. A genuine leak.
2. Removing someone from a shared row's audience did not hide it (one collection, nothing to delete).
3. Disabling a user did not hide shared rows from them.

---

## 2. Principles

1. **Reconcile, don't apply.** Desired state is a pure function of (users, rows, settings). Every pass compares
   it to observed state and converges.
2. **Enumerate by ownership, never by run set.** Walk every `shortlist_*`-labelled collection, not tonight's
   users. Paused, disabled, partial and crashed stop being special cases.
3. **Asymmetric confidence.** Demoting/hiding is monotonically private and needs no gate. Deleting needs a
   complete picture; if any read failed, demote and report, never delete on a guess.
4. **Preserve the leak-safe ordering.** Retire (demote/delete) any time; promote only after share filters are
   merged (`.claude/rules/plex-safety.md` rule 1).
5. **Idempotent, no churn.** Read before writing; write only on difference. A nightly converge over hundreds of
   collections costs reads, not writes (plex.tv is adaptively throttled).
6. **One writer.** A job and a run never write to Plex/plex.tv concurrently. Enforced by a flag plus a lock both
   sides take:
   - every `JobKind` declares `writes_plex` (a test asserts the catalogue is exhaustive);
   - writer jobs AND engine runs hold `jobs.plex_writer_lock()`. Runs taking it matters: `_plex_busy` alone only
     stopped a job _starting_ during a run, so a writer already mid-flight kept merging share filters through
     the start of one;
   - read-only kinds run concurrently up to `jobs.max_parallel_readonly` (default 3).

   `sync.users` is a writer despite its name: it renames Shortlist collections on the PMS inline
   (`rename_after_nickname`). Runs match collections by rendered title, so a rename landing mid-converge can
   make a live collection look orphaned, and converge deletes orphans.
7. **Failures find the operator.** Anything that exhausts its retries raises a notification.

---

## 3. Owner decisions

| Decision                   | Choice                                                                                         |
| -------------------------- | ---------------------------------------------------------------------------------------------- |
| Pause semantics            | **Hide**: demote all flags, keep the collection (so excludes still match); restore on unpause |
| Unattributable collections | **Delete, but only when the picture is complete**; otherwise demote + report                   |
| New accounts               | Write their filter **the moment we see them**, not at the next run                             |
| Other visibility changes   | **Targeted background filter writes**, only the affected accounts                              |
| Runs vs jobs               | **Separate.** Runs keep their page, SSE, per-user results, cancel                              |
| Naming                     | **Jobs** ("tasks" reads like something the user must do)                                       |
| Scope of jobs              | Everything touching Plex/plex.tv **except runs**                                               |
| Interactive feel           | Enqueue, then wait briefly: fast jobs still return their result inline                         |
| Container dies mid-run     | Mark the run **interrupted** on boot, then queue a `privacy.sync` (not a full rebuild: a crash-loop would re-curate the whole server repeatedly) |

---

## 4. Runs — what changes

1. `_promote_phase` returns the ratingKeys it promoted, so converge knows what it need not revisit.
2. `converge_phase` runs after promotion and clears `promotedToOwnHome` on any Shortlist collection promote did
   not reach. Own-home only, clear-only: monotonically private, needs no `filters_ok` gate.
3. Boot recovery: `create_app` aborts orphaned `queued`/`running` runs at startup (stamps `finished_at`) and
   queues a `privacy.sync`.
4. The retire phase covers pause-hiding and confident orphan deletion (`may_delete_orphans`, gated on a
   non-empty roster; an incomplete picture demotes rather than deletes).

### Why runs need no mid-run resume

Delivery is unpromoted; filters merge; only then promotion. A run killed at any point leaves rows visible to
nobody. Only LLM cost would benefit from resume, and the owner chose a fresh run over that complexity.

---

## 5. Jobs — the new system

A job is a short, mechanical, durable unit of maintenance. `jobs` table (migration 0043): `id, kind, payload
JSON, status, attempts, max_attempts, detail, error, result JSON, created_at, started_at, finished_at`. Payload is
data, never a closure, so a job survives the process that queued it.

**Lifecycle:** `queued → running → done | failed`. `running` at boot means the process died mid-job; startup
requeues it, so every kind must be **idempotent**. A sweep (`jobs.sweep`, every 5 min) requeues jobs stuck in
`running` past `STALE_AFTER` (30 min); `jobs.drain` ticks every 60s (every path that queues a job also drains
inline, so the tick only catches work queued while a lock was held, or retries after a backoff).

**Retries:** `attempts` / `max_attempts` (default 3) with backoff. Exhausted → `failed` → notification.

**Serialization** is by writer class, not worker count (§2.6). A writer holds an exclusive lock and also waits
while a run is active.

Easy to get wrong:

- **`sync.history` is read-only but still waits for a run.** The run refreshes history itself and both saturate
  the same PMS endpoints.
- **Losing the race is not a failure.** A run can start between a writer being claimed and the lock freeing;
  that job goes back on the queue with its attempt _returned_, or three unlucky nights would retire a healthy
  job.
- **A writer waits for another JOB, never for a RUN.** "Disable everyone" queues one `user.cleanup` per person
  and drains them inline, serially. A run holds the lock for its whole duration, and `_drain` awaits its tasks
  in a `finally` while holding the drain lock, so a writer parked behind a run would freeze the whole queue.
  The wait is bounded twice: skip if a run is in flight, and cap the acquire at `WRITER_LOCK_WAIT_S` (60s).

### 5.1 Job catalogue

The registered kinds are the `@handler` functions in `shortlist/server/services/jobs.py`; the manual subset
comes from `CATALOG` there (read it for the current list and each kind's `writes_plex`).

| Kind                           | Trigger                                                  | Does                                                              |
| ------------------------------ | -------------------------------------------------------- | ----------------------------------------------------------------- |
| `user.cleanup`                 | user disabled                                            | delete their collections (demote-then-delete)                     |
| `user.hide`                    | user paused                                              | demote all flags, keep the collection                             |
| `user.restore`                 | user unpaused                                            | re-promote to the row's placement                                 |
| `privacy.sync`                 | user enabled/disabled, audience change, new account seen, schedule | write the affected accounts' share filters              |
| `rows.visibility`              | row edit, midnight tick                                  | merge filters, then re-promote the affected row(s)                |
| `row.reconcile`                | row deleted/disabled/renamed/audience shrunk             | reconcile the row's collections, durable and retried              |
| `sync.check`                   | Tools button, schedule, post-run                         | the converge pass on demand (also orders the Recommended shelf)   |
| `sync.users`                   | Tools button, schedule                                   | user sync; enqueues `privacy.sync` for any new account            |
| `sync.history`                 | Tools button                                             | refresh watch history                                             |
| `watch.reconcile`              | schedule, Tools button                                   | credit plays against delivered picks                              |
| `backup.take`                  | Tools button, schedule                                   | write a database backup                                           |
| `maintenance.prune`            | schedule, Tools button                                   | retention pruning                                                 |
| `themes.rotate`                | schedule                                                 | rotate the seasonal themes                                        |
| `watching_account.transfer` / `.undo` | owner action                                      | copy a watching account's history to another / undo it            |
| `notify.send`                  | an alert or run outcome                                  | deliver one notification                                          |
| `assistant.run` / `.generate_theme` / `.request_send` / `.converge` | assistant request   | run the engine / author a themed row / send requests to Radarr/Sonarr / apply an approved change's follow-up steps in order |

---

## 6. The visibility matrix

Every case, and where it is handled. **E** = eagerly (job, seconds). **R** = reconciled (next run).

| Case                                | Their own row                                                   | Others' rows hidden from them                                                    |
| ----------------------------------- | --------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| Active user                         | built each run                                                  | E `privacy.sync` + R                                                            |
| **Paused**                          | E `user.hide`; restored on unpause                              | unchanged: excludes still match, collection kept                                 |
| **Disabled**                        | E `user.cleanup` (retried)                                      | E `privacy.sync` with `hide_all_shared`                                         |
| **Removed from Plex**               | R: demote always; delete only when the roster read succeeded    | n/a (no share)                                                                   |
| **New account**                     | next run builds it                                              | **E `privacy.sync` immediately** (closes the leak in §1.1)                       |
| **Not selected in a scoped run**    | untouched                                                       | R: excludes derive from server state, already correct                            |
| **Run errored / cancelled**         | delivered unpromoted (safe)                                     | R                                                                                |
| **Managed user**                    | skipped                                                         | excluded only when `remote.restricted and remote.restriction_profile` (`engine/privacy.py`); see §12 "A hide that Plex will not accept" |
| **Per-person row, audience shrunk** | E delete their collection                                       | R                                                                                |
| **Shared row, audience shrunk**     | one collection, nothing to delete                               | **E `privacy.sync`** for the dropped accounts                                   |
| **Row disabled**                    | E `row.reconcile`                                               | R: union-only, stays excluded                                                    |
| **Owner**                           | own row only                                                    | structurally impossible: no share with yourself (owner sees every row in the Collections tab) |
| **Left alone (`manage_sharing=0`)** | unaffected: they still get a row if enabled                     | **none, by request**: E removes ours; a RESTRICTED shared row's exclude is kept  |

---

## 7. Implementation

**Library choice: none, build it (~200 lines).**

- Celery / RQ / arq / dramatiq / procrastinate need Redis or Postgres: a deployment regression for a
  single-container self-hosted app.
- **Huey** (`SqliteHuey`) is brokerless but its docs say it "does not guarantee at-least-once delivery... does
  not do acknowledgement of completed tasks": a task popped when the process dies is lost, and durability across
  a crash is the point. It also needs a second OS process and a `peewee` dependency.
- **APScheduler** stays a pure in-memory trigger rebuilt from the DB each boot; `_queue_and_drain`
  (`scheduler.py`) is all its cron jobs do.

`jobs` extends the pattern `runs`/`run_users` already proves: claim a row inside `BEGIN IMMEDIATE` (SQLite has no
`FOR UPDATE SKIP LOCKED`); the sweep requeues anything stuck in `running`.

**UX: Tools triggers, Runs shows history.** Sonarr/Radarr split _System > Tasks_ (trigger + brief status) from
_Activity > History_ (the log); only Jellyfin merges them. Do not conflate the trigger with the log.

---

## 8. Phasing

Shipped. Pointers to what exists now:

- Placement grid, `off` state, per-collection Recommended, managed-user routing: `engine/pipeline.py` promote.
- `converge_phase` (own-home, clear-only); `promote()` no longer defaults `home=True`.
- Jobs table, worker, boot recovery, failure notification: `server/services/jobs.py`.
- Background work runs as jobs (`user.cleanup`, `user.hide`, `user.restore`, `row.reconcile`, `sync.*`,
  `backup.take`, `privacy.sync`); each is enqueued then drained inline.
- Eager filter writes: every path owing one goes through `jobs.queue_privacy_sync` (§12).
- Pause = hide, unpause = restore (converge takes a paused user's rows off every surface, keeping the collection
  and label).
- UI: Jobs page under `/activity?tab=jobs` (§11.D).

---

## 9. Open items

Items from the 2026-07 audit, checked against the code on 2026-12-03.

- **Own-home flag on a row written `home=False`.** Three collections once read `promotedToOwnHome=1` on a live
  server. The cause was never found. `converge_phase` (`shortlist/engine/pipeline.py:converge_phase`) clears
  that flag on any Shortlist collection promote did not mean to place on the owner's Home, so a recurrence
  heals on the next run.
- **`_promote_phase` once read the RAW `config.rows`** instead of the effective specs. Fixed: it reads
  `ctx.config.per_person_rows()` (`pipeline.py:_promote_phase`). Do not "fix" the title->spec lookup.
- **Fake-backed tests and placement.** Some tests in `tests/integration/test_engine_vs_fake.py` pass `rows=`
  explicitly; many build `EngineConfig` without rows, so their
  promote assertions cover the no-spec fallback.
- **F5 (disabled shared rows never retired): fixed.** `converge_phase` retires them (`retired_shared`).
- **F6 (promote only walks targeted libraries): fixed.** `_promote_phase` promotes across every delivery library,
  and the leak sweep covers the rest.
- **F7 (self-exclusion never healed): fixed.** The share-filter prune takes an account's own label out of its own
  filter (`shortlist/engine/privacy.py`, `excluded_from_self`).
- **F8 (restricted accounts have no fixture): fixed.** `tests/fixtures/plextv_restricted_user.json`.
- **F9 (placement lost when a title cannot be mapped).** Open: the audit's wording is the only record; no code path or test was found for it.
- **F10 (roster snapshot staleness): open.** See §11.C.

---

## 10. Architecture review — what it caught

Four HIGH findings, all real, all in code that passed a green suite. The review runs before the `dev` push
because a `dev` push is already live.

- **H1 — converge demoted every SHARED row.** "Legitimately on the owner's Home?" was `label ==
  shortlist_<owner_slug>`, but a shared row is labelled `shortlist__shared_<rowslug>` and belongs on the owner's
  Home when its placement says so. Fix: an `allowed` SET (owner label ∪ configured shared rows wanting Home).
  "Whose row is this?" has two answers (per-person and shared); any check on one must consider the other.
- **H2 — `is_running()` returned False during a cancelled run's merge+promote.** Cancellation is cooperative: the
  engine still merges filters and promotes everyone delivered. Fix: `bool(self._cancels)`. "Cancelled" is not
  "stopped".
- **H3 — the new-account filter write bypassed `RunService._lock`** (an inline `engine_run` from an HTTP handler
  the scheduler also fires), so two passes merged from independent roster snapshots and a lost update drops an
  exclude. Fix: enqueue `privacy.sync` and drain. Anything doing a full engine pass goes through the queue.
- **H4 — disable cleanup lost its `events` audit row** when moved to the queue. The handler writes the Event
  itself now. Moving work behind an abstraction can silently drop an audit obligation (rule 10).

MEDs: dry-run converge reported `0` regardless of state; `run_pending` had three callers and no mutual
exclusion; boot recovery waited out `STALE_AFTER` before requeuing; the no-spec promote fallback defaulted
`recommended=True`, which could force an `off` row onto the shelf; `POST /api/system/sync-check` duplicated the
`sync.check` job without its safety checks (deleted).

---

## 11. Hand-over list (historical; superseded by §12)

A (settings changes reconfiguring Plex) is covered by §12 root cause 3. B (issue #20, managed users) is built:
`engine/privacy.py` gates managed accounts on `remote.restricted and remote.restriction_profile`. C is still open (below).

### A. Settings changes

Settings that change what Plex should look like need a job on change: `privacy.hide_shared_from_disabled` ->
`privacy.sync`; `row.name_template` -> rename (§12 H7). `rows.manage_shelf_order` and `label_prefix` have no
trigger (a `label_prefix` change would be a migration, not a job). `jobs.KINDS` stays an allow-list; these are
enqueued server-side, never from the generic button. A job that exhausts its retries writes a `job.failed`
Event, which the bell reads via `_failed_jobs` (`notifications.py`).

### B. Issue #20 — managed users

`tests/fixtures/plextv_restricted_user.json`: a restricted account already carries `filterMovies`/
`filterTelevision` (a `contentRating=` parental filter), and `merge_label_excludes` byte-preserves it while adding
a `label!=` condition. `FilterWriteRefused` treats a 422 on a restricted account as safe-to-skip. `privacy.py:sync_user_restrictions` skips a managed account only when it carries a restriction profile, so
a managed account with no profile is written excludes like any other. Unverified: that write against a real
managed account with no rating profile (no recorded fixture).

### C. F10 — roster snapshot staleness

`_privacy_sync_phase` reads the roster once (`ctx.plextv.list_users()`), then merges each account against that
snapshot. On a 48-account server the write loop takes minutes, so a filter edited in Plex Web meanwhile is
clobbered (still a merge, rule 3, but against a stale read). The code does not re-read before each write; its one
later fresh read only verifies the writes persisted. Proposed fix, not built: re-read immediately before each
write, one extra plex.tv call per account.

### D. Jobs page UX

The Jobs UI lives at `/activity?tab=jobs` (`/jobs`, `/tools`, `/schedule` redirect; `LegacyJobsRedirect` in
`web/src/App.tsx`). Two areas:

- **Jobs**: one line per job, grouped **Run now** (the `manual` kinds) and **Automatic**. The line carries name,
  last outcome, next scheduled run and the button; expanding reveals description, settings, last detail and its
  own history (`GET /jobs?kind=`). Live state (progress bar, drift preview and Fix button) renders without
  expanding: a result you must expand to read won't be read.
- **Activity**: every run across every kind, newest first, filterable All / In flight / Failed, rows expanding to
  `payload`, `result`, timings and error. Names jobs in plain English, never the raw kind.

Labels, descriptions and the `manual` allow-list come from `jobs.CATALOG` via `GET /api/system/jobs/catalog`, so
the page cannot name a kind the API refuses to run. Do not give every job a permanent full card (nine is ~1800px
of scroll) and do not drop the cross-job feed.

**The header feed is not the Jobs page** (`JobKind.routine`, `exclude_routine` on `GET /jobs`). `watch.reconcile`
is queued once per playback stop: on a 46-user server 165 of 197 jobs queued in a day (84%), which owned all five
slots of the header's Recent list and popped a success toast every nine minutes. Routine kinds are dropped by the
SERVER, not filtered in the SPA, because a client filter over a fetched page cannot work when noise outnumbers the
page; leaving the poll also silences the toasts. A FAILURE is never routine (a failed reconcile is the only signal
that a partial watch went uncredited), and an unclassified kind counts as news.

---

## 12. Mutation audit — every state change, and whether it reaches Plex

A full walk of every state change reachable from the API/UI, asking: does the necessary Plex or plex.tv action
actually happen, and when? Ranked by exposure. The CRITICAL and all thirteen HIGH findings are fixed; they are
kept because the _shapes_ recur and several fixes are load-bearing in ways the code alone doesn't explain.

The signature defect of this codebase: a privacy surface asserting a guarantee it has not verified (a screen
headline contradicting its own red panel, a summary escalating on one failure list while ignoring its sibling).
Ask of every new status or summary what it actually read.

### The three root causes, and what replaced them

1. **Reconcile addressing was wrong.** Per-person collections were addressed by "the title the latest completed
   run recorded" (`_delivered_titles_by_user`). Rows have their own crons, so the latest run is routinely scoped
   to ONE row: delete row B the morning after row A ran and nothing was removed, audited as "removed 0".
   `DELETE /api/runs` emptied the record while claiming to change nothing on Plex.

   Now every reconcile addresses collections **from Plex, by label + the title the row's own template renders
   to** (`_rendered_titles`, `collection_reconcile.py`), unioned with recorded titles as a fallback. Rendering
   covers every static / `{library_name}` / `{user}` template regardless of run history; the recorded title
   covers `{top_seed}`, which renders differently every run. The template is read from the DB (`row_template`);
   the DELETE path carries it in the job payload instead, because the row is gone by the time a retry runs.

   A rename of the PERSON (nickname edit, Tautulli rename) needs the _previous_ display name to find the
   collection; `old_display_names` carries it.

2. **The job catalogue was half-wired.** Reconciles were bare `run_in_executor`: no retry, no `Job` row, no
   `_plex_busy()` check, so a Plex outage lost the work and a row delete could write mid-delivery. Now the
   automatic reconciles (delete, build flip, audience shrink, row disabled, library narrowing) are queued as
   `row.reconcile` and drained inline, and `user.restore` mirrors `user.hide`. The one still inline is the
   interactive **cleanup** button, which must return what it removed. It takes `plex_writer_lock` itself, on
   uninstall's policy: 409 while a run is in flight, a bounded wait (`WRITER_LOCK_WAIT_S`) behind a writer job,
   no lock for a dry run.

3. **Settings PATCH was inert.** It now compares before/after for the two settings that change Plex,
   `row.name_template` and `privacy.hide_shared_from_disabled`, and fires the rename or the filter pass.

### The one entry point for owed filter writes

`jobs.queue_privacy_sync(state, reason)`: enqueue `privacy.sync` and drain. `privacy.sync` is `engine_run(ctx,
[])`: it merges every account's filter and creates, promotes and delivers **nothing**, so it can only make the
server more private (rule 1). That is why it is safe from a mutation handler, and why a targeted `filters.apply`
was not built (a second, less-tested implementation of the same merge).

**One exception (`users.manage_sharing`):** for an account the owner marked "leave my Plex sharing alone", the
pass REMOVES Shortlist's excludes from that one account (`privacy.clear_our_excludes`) instead of merging, which
makes that account less private by request. It stays handler-safe because no row is created or promoted and
every OTHER account still excludes this person's label. Anything else that widens visibility from a handler needs
its own argument; this is not a general licence.

Callers: a shared row's audience changing either way (C1), a build flip, a shared row deleted, someone turned off
(H5/H6) or back on, un-paused, an account demoted out of `owner` (H12), the `hide_shared_from_disabled` toggle
(H4), and `users.manage_sharing` flipped either way (`api/users.py`).

### Ordering, and why the queue is NOT the mechanism

Outside a run the only job that makes something more visible is `user.restore`, so ordering is enforced there,
**inside the handler in straight-line code**: `_user_restore` calls `engine_run(ctx, [])` (merge every filter,
build nothing) and only then `promote_user_rows`. If the merge raises, the job is retried and nothing is
promoted.

Do not model this as two queued jobs (`privacy.sync` then `user.restore`) relying on FIFO. The queue is not FIFO
once a retry is involved: `_claim` steps over any job whose backoff has not elapsed, so a filter pass that failed
against a 503 plex.tv is skipped and the promotion behind it lands anyway against a healthy PMS, the exact leak
the ordering prevents.

**If job B must not run before job A, they are one job.** The queue guarantees durability and retry, never
sequence.

Disable is safe either way (both directions only remove visibility): every `user.cleanup` is enqueued before the
single `privacy.sync`, so filters are computed from what is left. One pass for a bulk disable.

### Destructive sweeps need a floor check

`sync_users` switches off anyone missing from the plex.tv roster (H13) and queues deletion of their collections,
unattended, on the daily sync. Bounded twice:

- **Empty roster: do nothing.** A 200 with an empty container is a real plex.tv response and would have disabled
  every user. `PlexTvClient.list_users` skips non-`<User>` elements, so a response-shape change cannot
  manufacture the same emptiness (rule 11).
- **Half or more departing at once: refuse and report.** A truncated read looks like a mass departure. One person
  leaving acts immediately; half at once writes a `user.departed.refused` Event instead.

Both mirror `converge_phase`, which gates orphan DELETION on `bool(known)`.

The sweep has two halves:

- **Mark**: stamp `departed_at` on every non-removed, non-owner account missing from the roster. No Plex write; it
  covers accounts already switched off too (deleted Home users are typically never enabled, and
  `DELETE /users/{id}` 409s on anyone not departed, so unmarked they were unremovable).
- **Act**: switch off and queue `user.cleanup` + a privacy pass. Only for accounts that were ENABLED (the only ones
  with rows on Plex).

So the floor check is two ratios and either refuses the whole sweep. The enabled ratio guards the destructive
half and stays measured against the enabled population (widening its denominator would let a partial read
through on a server whose accounts are mostly off). The second covers marking, which writes nothing to Plex but
UNLOCKS Remove, and Remove drops picks and run history for good. `owner` is excluded from both by TYPE, not id:
`/api/users` never returns the server owner.

**The third site: uninstall's restore loop (issue #96).** Same empty-roster hazard, opposite direction: the
omission is failing to WRITE. `restore_user_restrictions` asked plex.tv per account, so an account that had left
raised `LookupError` through a loop with no per-user guard, aborting the remaining restores AND the collection
deletion and row disabling after them; the rows rebuilt on the next scheduled run. `privacy.resolve_restore_targets`
now resolves every snapshot against ONE roster read. It is bounded by CORROBORATION, not a veto:

- **Three buckets** all the way out to the API (`filters_skipped` / `filters_unreachable` / `filters_failed`).
  An account the roster omits is _departed_ only if `user_sync` already recorded it gone (`departed_at`/
  `removed_at`): two independent observations. Otherwise it is _unreachable_ (a partial or empty read looks the
  same), reported as retryable, never as gone.
- **The preview says it too.** The dry run is the rehearsal people trust (rule 8); "plex.tv could not see N of
  your accounts" should stop an operator typing UNINSTALL.
- **plex.tv listing NONE of our accounts is its own message** naming both readings (owner un-shared everybody, or
  the read failed), not "run it again", which for the first owner is a loop that can never close.
- **No hard refusal on an empty roster.** It is a dead end for an owner who has wound down every share: an empty
  roster never marks anyone departed (`gone = ... if roster else []`), so they could never uninstall. Reporting
  keeps a bad read honest; refusing moves the failure.
- **No ratio veto either.** Skipping a restore is an omission, not a destructive act, the operator typed
  UNINSTALL, and the omission is named in the response, events and page.

Two ordering rules from the same fix:

- **Rows are switched off FIRST**, before anything touches Plex. Disabling last meant a Plex-phase failure left
  the schedule armed and the nightly run rebuilt the collections and re-merged the excludes just removed.
- **Collections are deleted BEFORE the excludes hiding them are restored** (rule 1 in reverse). Restoring first
  strips each account's `label!=shortlist_*` while rows still exist and are promoted (issue #88's state) for a
  full section walk. Delete-first cannot leak: a failure leaves excludes in place, an omission.

A run ALREADY in flight is refused with a 409, not waited on: it would keep merging `label!=shortlist_*` from an
earlier roster into accounts the restore just put back, and blocking on the writer lock would hold the request
silently for minutes (one TV-library write costs ~16s on a large server). Uninstall also takes
`jobs.plex_writer_lock()`: it deletes collections and merges filters like any writer, and without the lock a
privacy sync mid-uninstall re-merges excludes onto accounts the restore already put back (the rule 3 clobber).

Audit: events were written after the whole job, so an exception in a later phase discarded the record of what
had already changed (rule 10), and a restore whose read-back disagreed reported an error with no diff though the
PUT had landed. `RestoreVerificationError` now carries what was written, the handler audits it as a write it
could not confirm, and the summary event carries `stopped_by` so a partial uninstall never asserts a clean one.

### Safe mode is per call site, not per client

`SHORTLIST_DRY_RUN=1` ORs into `ctx.config.dry_run` in `build_context`, but neither `PlexClient.promote` nor
`demote_all` has a dry-run branch, so **the guard has to be where the call is made**. `_promote_phase` had one;
the `promote_user_rows` extraction did not, which stayed invisible until `user.restore` became a second caller:
under safe mode an un-pause previewed the hiding and performed the showing. The guard now lives inside
`promote_user_rows` and `_user_hide`. **Anything that calls a `PlexClient` write method directly must check
`ctx.config.dry_run` itself** (rule 8).

### What each finding was

| #     | Mutation                                     | Was                                                                                                                                                                                                                  | Now                                                                                                                               |
| ----- | -------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| C1    | Someone removed from a SHARED row's audience | Gated on `build == "per_person"`, never true for a shared row. A shared row is ONE collection, so deletion cannot hide it; only a filter write can, and none was enqueued. **The dropped accounts kept seeing it.** | Both directions queue `privacy.sync`                                                                                              |
| H1    | Any per-person reconcile                     | Addressed by the latest run's breakdown (root cause 1)                                                                                                                                                               | Addressed from Plex by label + rendered title                                                                                     |
| H2    | `DELETE /api/runs`                           | Silently disarmed every reconcile                                                                                                                                                                                    | Reconciles no longer read run history as their primary source                                                                     |
| H3    | Row `enabled: true→false`                    | Nothing fired; the next run removed it only for users it processed, and a row with no schedule has no next run                                                                                                       | Queues `row.reconcile`                                                                                                            |
| H4    | `privacy.hide_shared_from_disabled` toggled  | Settings PATCH inert                                                                                                                                                                                                 | Queues `privacy.sync` on a real change                                                                                            |
| H5/H6 | Disable a user (single or bulk)              | Collections removed, but their OWN filter never written, so an opted-out account kept seeing public shared rows                                                                                                      | `user.cleanup` per user, then one `privacy.sync`                                                                                  |
| H7    | `row.name_template` changed in **Settings**  | Only the Rows page reconciled; the next run built a SECOND collection and left the old one labelled and promoted for ever                                                                                           | Renames via `run_row_rename_from_plex`, keyed on the previous template                                                            |
| H8/H9 | Row `media` or `library_keys` narrowed       | Collections in the dropped libraries were never removed, never refreshed, and re-promoted every run by promotion's no-spec fallback                                                                                  | `stranded_sections` (`server/services/row_editing.py`) diffs old vs new `target_sections`; only the libraries it left are swept. An unreadable Plex removes NOTHING |
| H10   | Row `build` per_person→shared                | Inherited H1                                                                                                                                                                                                         | Fixed with H1; also queues `privacy.sync`                                                                                         |
| H11   | ALL collection reconciles                    | Bare `run_in_executor`: no retry, no `Job` row, no `_plex_busy()`                                                                                                                                                    | Queued as `row.reconcile`                                                                                                         |
| H12   | `_sync_owner` demotes a stale OWNER→SHARED   | That account had NO excludes while typed owner (rule 5), and nothing fired                                                                                                                                           | `_sync_owner` reports demotions; the caller queues `privacy.sync`                                                                 |
| H13   | User disappears from the plex.tv roster      | Stayed enabled: every run tried their dead share token, and their collection sat promoted to Shared Home with no user left to see it                                                                                 | The sync turns them off (keeping their history) and runs the whole tested disable path                                            |

### Still open and later additions

- **`{top_seed}` restore placement: closed.** `promote_user_rows` takes `placement_keys` ({ratingKey -> row slug})
  from the ledger and prefers it over any title, so an un-paused `{top_seed}` row gets its configured placement
  even with run history wiped.
- **MED, by design:** placement / pin_top / mute / content settings are next-run-only. They change what a row IS,
  not who may see it.
- **`POST /system/backups/restore`** re-widens `shared_labels` when the restored copy predates an audience
  narrowing. Correct for the config being restored, and said: the response carries a `privacy_note`, the Jobs page
  shows it before the confirm and after, and a `backup.restore` Event records it (rule 10). It does not re-narrow
  anything; that is the operator's call.
- **LOW, closed:** `DELETE /collections/{id}/poster/image` clears `mode` and reverts artwork on Plex; a dead
  `shortlist__shared_*` exclude is pruned once collections were successfully enumerated and the label is provably
  absent (never on a failed read, §14); repointing `plex.url`/`plex.token` at a DIFFERENT machine is refused,
  because every record is scoped to one server.

- **A hide that Plex will not accept (issue #76).** The one mutation here that cannot reach Plex. `privacy.py`
  skips managed accounts with a parental restriction profile because plex.tv rejects a label filter for one; a
  comment justified this with "it sees ZERO collections of any kind anyway". True of `little_kid`, **false of
  `older_kid`**: on a real server such an account listed three collections, so nothing hid other people's rows
  and nothing said so.

  There is no code fix: hiding a row IS the share filter Plex refuses, and changing someone's parental controls
  is not Shortlist's to do. What exists is the honest version: `unhidden_rows_visible_to()` reads the account's
  own view with its own token, compares ratingKeys against the delivery ledger (never titles: every row is named
  from the same template and differs only by an invisible marker, so a title comparison reports a person's OWN
  row as somebody else's), and records the result on the run. It surfaces as a non-dismissable dashboard alert, a
  badge on the Users list and an escalation on the person's page, naming the two fixes the owner has: Restriction
  Profile -> None, or turn the person off in Shortlist. Deliberately **not** a promotion blocker: failing the run
  would punish every other user for one account's Plex settings, permanently. An assumption about another system
  written as a comment instead of a probe is how a privacy gap hides for a year (rule 4).

- **The "Your requests" row removes itself (issue #127).** The one row kind whose empty state is a DELETE: once the
  last requested title is watched, leaving the collection would keep watched titles in it. In `rows._run_user`,
  for each target library where `build_requests_picks` returns nothing, `remove_row` (`delivery.py`) deletes that
  person's collection for that row in that library. It runs under `ctx.write_lock`, is `dry_run`-aware, addresses
  by rendered title plus the ledger ratingKey, scopes to the `shortlist_<slug>` label like every removal, and
  records the section keys it deleted in `removed_deliveries` so the persist path forgets those ledger entries (a
  reused ratingKey is never re-presented). Deletion only makes the server more private, so the privacy side needs
  no new write.

  The gate is `RequestLedger.complete`. `collect_requests` reads every configured source once per run and flips
  `complete` False when any fails (or answers a shape that can only be a broken read: Overseerr with no users AND
  no requests). While False, picks still build but the removal branch does not run: a source outage reads as
  "nothing requested" for everyone and would take every person's row off in one night. §14's rule applied to a
  third source of "nothing here".

- **Runless jobs audit what they did to Plex.** The run persister was the only place a pass's deletes and filter
  writes became events, so a job that persists no run changed Plex with no record (a `privacy.sync` took a deleted
  shared row's exclude off ~46 accounts with no event; rule 10). Filter writes (`run.privacy_sync`), sweep deletes
  (`run.sweep`), converge demotions (`run.demote`) and orphan deletions (`run.orphan_delete`) are emitted by
  shared functions in `run_persistence.py` (`audit_filter_writes`, `audit_sweep`, `audit_demotions`,
  `audit_orphan_deletes`), which the run path and `jobs._audit_runless_pass` both call. The latter covers
  `privacy.sync`, `user.restore`, `rows.visibility` and `sync.check`, stamps each event with `job` and a null
  `run_id`, and commits in its own session before any check that can raise, so a retry that finds nothing left to
  do does not lose the record. Each emitter writes nothing for an empty list. Only `sync.check` can record an
  orphan delete: the privacy passes (`engine_run(ctx, [])`) are handed no authority to delete.

- **Last season's collection is never shown for the next one (issue #137 C-1).** A seasonal row that builds
  nothing in a library tonight leaves that library's collection as it was, filled for the previous season. Every
  door that promotes (the run's `_promote_phase`, `rows.visibility`, which a season PUT or DELETE also queues, and
  `user.restore`) passes `pipeline.built_seasons`, and `promote_user_rows`/`promote_shared_row` treat a
  collection whose record is not tonight's season as dormant: hidden, never deleted. "Tonight's" means the same
  slug with a recorded day no further from tonight's day, either side, than the window is wide (lead + after;
  `RowSeason.holds`, window from `row_season_on`). A season whose date the owner moves by no more than that keeps
  its built rows shown. A slug-and-YEAR comparison was wrong (Diwali moved from March to November showed March's
  collection); another year's showing is 365 days off against a window of at most 120. A one-sided "day before it
  opens to the day it closes" check hid a row moved one day EARLIER with no days after, the default.

  The record is `deliveries.season` (migration 0096), written on the persist path from each breakdown entry, with
  the stored picks' recipe as fallback for older PER-PERSON deliveries (a shared row stores no picks recipe, so its
  pre-0096 deliveries have no record and are promoted as before). A run lays its own deliveries over both, as
  `live_delivered_keys` does. A person whose in-season seasonal row built nothing is a promotion candidate, so the
  hiding happens on the run too. Season PUT/DELETE queue a pass (`season_rules.pass_owed`) for every enabled
  following row shown before or after the edit whose shown-today answer, or the day or window it shows, changed.
  The pass, not the gate, judges the ledger's own record: a gate guessing from the season's pre-edit day skipped
  the pass on a second edit before the next run. A rename or an edit to a field the rule's kind ignores queues
  nothing.

### Corrections

- §11.A: `notifications.py` does read failed jobs (`_failed_jobs`).
- §6 "Row disabled -> E `row.reconcile`" and §8 "unpause = restore" are true now.

---

## 13. The delivery ledger

`deliveries`: `(collection_slug, user_slug, library_key) -> rating_key, title, updated_at` (migration 0045).
Written on the run's persist path (`run_service._record_deliveries`) from the per-(row, library) breakdown, which
the engine stamps with the collection's ratingKey.

**Why it exists.** Every on-demand reconcile must answer _which object on the server is this row, for this person,
in this library?_ Three sources, all still used and unioned because each covers what the others cannot:

1. **The latest run's breakdown.** Scoped to one run, and the latest run is routinely a DIFFERENT row;
   `DELETE /api/runs` erased it. This was root cause 1 of §12.
2. **Rendering the row's name template.** History cannot break it, but a `{top_seed}` title differs every run, so
   it is unrenderable; `_rendered_titles` returns nothing for those rather than match every row.
3. **The ratingKey.** The identity Plex writes on. Survives renames, template changes, cleared history and a
   title that never repeats.

The ledger is empty for a row delivered before 0045 or never delivered, and nothing backfills it: there is no
source to backfill FROM.

**Scoping.** A ratingKey narrows the search, never widens ownership. Every candidate is still found via
`find_owned_collections(section, shortlist_<userslug>)`, and `delete_owned_collection` refuses anything without a
`shortlist_` label, so a stale key cannot reach another user's row or a Kometa collection (rule 4).

**Lifecycle.** Rows are upserted per delivery and deleted when their collection is removed, only after a REAL
removal (a dry run leaves the ledger intact). Keyed by slug, not foreign key: the row being described is usually
the one being deleted, and a cascade would take the answer with it.

---

## 14. The second review round

Three HIGH, all in the §13 work and the LOW cleanups.

### Removing an exclude needs evidence, not just the absence of an exception

`collections_known` was set from "`owned_collections()` did not raise". A PMS mid library-index rebuild answers
**200 with no collections**, indistinguishable from "every row is gone". Since `wanted` is derived from that same
empty enumeration, one such read stripped every `shortlist__shared_*` exclude from every account and nothing
re-added them. `stale_shared` (the prune that un-hides a row when someone is added to its audience) had the same
dependency. So **every** removal is gated on `existing_lower is not None`, i.e. `collections_known AND
stored_labels`; `dead_shared` additionally requires the config to have stopped declaring the row shared.

Cost, deliberate: when the PMS read fails, an account added to a shared row's audience stays hidden from it until
a read succeeds. A successful-but-empty read is logged, so "I added Sarah and she still can't see it" is
answerable from the log.

**Rule: an empty result is not evidence of absence.** Anything that DELETES or UN-HIDES on "I looked and it wasn't
there" needs a floor check on the lookup itself (seen in the plex.tv roster sweep, converge's orphan deletion and
this prune).

### "Attempted" is not "removed"

`_forget_deliveries` dropped ledger rows per (row, user), but a NARROWED row removes only the libraries it left.
Narrowing media to movies deleted the TV collection and forgot the _Movies_ entry too, and for a `{top_seed}` row
that entry is the only thing that could address it again. It filters on `in_sections` now.

### Patch scripts and mocked tests

`sync.users` once read `state.app`, which nothing sets, so the nightly roster reconcile failed every attempt; a
multi-edit patch script had raised on a later assertion and earlier edits went unnoticed. **Re-verify the whole
file after a multi-edit script fails partway.** It survived a green suite because the scheduler test mocked
`enqueue` and `drain_now`. `test_each_handler_actually_runs` now enqueues and drains for real against a live
`app.state` and asserts no `AttributeError`/`TypeError`.

### A durable job must distinguish "broken" from "not applicable"

Making `sync.users` a job turned "Plex is not connected yet" from a log line into three retries, a `failed` row
and a bell notification, nightly, on any install with an unfinished wizard. `_sync_users` now catches the 409 and
returns a skipped result (as `sync_watched` does). **Anything moved onto the queue needs its not-applicable states
classified, or durability turns them into noise.**

### Defence in depth on the linked server

`ContextBuilder.build` refuses to build when the PMS reports a different `machine_id` than the linked `Server`
row. The settings guard fires only when the new server ANSWERS at save time, so a box that is down then and up
later slipped past, and a stranger's PMS enumerates zero Shortlist collections, the empty-read input the prune
must never act on.

---

## 15. Live verification on a large production server

Verified against a real 50-account server with a throwaway row and the owner's own guest account: the ledger
records real ratingKeys; narrowing and widening a shared row's audience adds and prunes the exclude on plex.tv;
narrowing media removed only the TV copy; row delete removed both and emptied the ledger; pause/unpause restored
flags identically with filters merged first in one job; disable removed collections and wrote the person's own
filter; `sync.users`/`sync.history`/`backup.take` ran as jobs; dead shared-row excludes were pruned.

Robustness measured: `docker kill` mid-RUN leaves the run `aborted` and boot queues a `privacy.sync`; a job left
`running` by a dead process is requeued at boot and completes unaided; a job stuck `running` >30 min with the
container up is caught by the 5-minute sweep; a handler removed in an upgrade fails cleanly, retries to its limit
and reaches the bell.

**The one bug unit tests missed:** `user.cleanup` removes a user's WHOLE label in one call, which the per-row
`_forget_deliveries` never sees, so disabling someone left the ledger pointing at dead ratingKeys. Bounded, but
it grew for ever and made the audit lie. `forget_user_deliveries` runs on the cleanup path now. Every unit test
exercised the per-row path; only a live disable surfaced it.

---

## 16. The bug live testing found that no test would have

**A scoped run rebuilt a DIFFERENT row's collection as itself.** `deliver_rows` takes `sole_row`, which licenses
treating a title mismatch as an in-place RENAME, safe only when one row could have moved. It was derived from the
rows the run BUILDS (`specs`, already filtered by `cfg.should_build`), not the rows the user HAS. Every row has
its own cron, so every scheduled run is scoped: row A's 3am cron announced "this user has one row", found row
B's collection alone in the library (all of a user's rows share one label; only the title differs), and rebuilt it
as row A. Row B was destroyed and the run reported a normal delivery. Now derived from `owned` (audience-and-mute
filtered, NOT scope filtered).

Why nothing caught it: unit tests build with `build_only=None` so `specs == owned`; the full-stack test built both
rows in one run (two collections per library, and the rename path requires exactly ONE). The failing shape is
two rows configured, one built so far, a scoped run for the other: what happens the first night after anyone adds
a second row. The regression test reproduces that sequence.

**Lesson:** `should_build` is a _scope_ filter; anything reasoning about what a user HAS must not read through it.

---

## 17. The third review round: the other doors

Two more ways a row's build or removal reaches a different row's collection, both pre-existing.

- **Muting a row could DELETE a different row's collection.** `remove_row` matches a muted row's collection by
  rendered title. A `{top_seed}` (or blank) template renders to the bare `DEFAULT_ROW_NAME`, and per-person rows
  share one label told apart by title ALONE, so muting one row deleted whatever else was titled that: the live
  default row or a cold-start row, in every library, every run. `context_builder._retired_rows` guards this for
  DISABLED rows; the guard now lives in `remove_row` too, **per library**, not once up front (a `{library_name}`
  template collapses to the bare default only with no library name, and inside the loop there always is one;
  guarding globally would stop the default row from ever being un-muted).
- **A muted row's leftover collection was still takeover-able.** `remove_row` cannot remove a muted row whose
  title is unrenderable, so its collection remains. `owned` is therefore filtered by audience only: **every row
  that could still have a collection under this label**, regardless of mute or scope.
- **The ledger became a promotion input, so its invariant expired.** "A stale key cannot reach anything" held
  when the ledger only NARROWED removals; once `promote_user_rows` read it, a stale key selects the RowSpec whose
  placement flags get written. Now `by_key` applies the same audience check as the title path, and an ambiguous
  key (two rows claiming one collection) falls through to the title map.

**The pattern:** identity questions answered by matching titles. A title is not an identity here (one label, many
rows, some titles unrenderable). The ledger is the answer; delivery was the last place guessing (§18).

---

## 18. Delivery answers identity by ID

`_deliver_one`'s identity question (is the collection in front of me this row's, under a title it no longer
renders to? rename-in-place versus orphan-and-rebuild) was answered by counting: `sole_row and len(owned) == 1`.
Now, in order:

1. **Exact title match** (the common case).
2. **`delivered_key`**: the ratingKey the ledger says this row put in THIS library, matched against the
   collections under this user's label. Works for a multi-row user.
3. **The `sole_row` count**, kept: still the only answer for rows delivered before migration 0045, for direct
   engine/CLI runs where `delivered_keys` is empty, and whenever a key was dropped as ambiguous.

It is exactly as right as the ledger. Guards:

- **Scope.** A key is matched only against `find_owned_collections(section, shortlist_<user>)`, so a wrong key can
  reach another row of the same person, never another user's row or a foreign (Kometa) collection.
- **Ambiguity.** `_delivered_keys` drops any ratingKey two rows claim; delivery falls back to the title. Reachable
  if a run died between the delete and the persist on a repair that recreates a row; self-heals next run.
- **In-run reuse.** Plex ratingKeys are reused rowids: the sweep can free row A's id, row B create and be handed
  it, and row A then match B's brand-new collection. A key this run has ALREADY delivered to is withheld
  (`_claimed_this_run`, reads the run's own breakdown).
- The identity branch keeps the account-marker check the count branch has: a pre-marker collection shares its tag
  with other users, and retitling one would hand this person sole ownership of an object holding several people's
  picks. The sweep removes those first, but that guarantee lives in another module.

Payoff: a rename works for a multi-row user. `sole_row` could authorise one only for someone with exactly ONE
row, so every multi-row user accumulated a stale duplicate per rename (still labelled, pushed onto their own Home
by `_promote_one`'s no-spec branch, swept by nothing).

Tests: `_delivered_keys`' key shape is asserted as a literal tuple (swap two elements and every lookup silently
misses with a green suite), plus the ambiguity drop, the multi-row rename, and the hijack (a poisoned ledger
pointing one row at another's collections).

---

## 19. The Recommended shelf: a co-managing tool owned it

Symptom: the "Movies Picked for You" rows sat in three disjoint blocks (27 top, 5 middle, 14 stranded at the
bottom, of 46). Privacy sync and "Check and fix rows" changed nothing. Nothing was orphaned: all rows were
labelled, marker-verified, in the ledger and carried identical promotion flags.

### The cause is another tool, on a faster clock

`agregarr` runs a **"Randomize Home Order" job every 30 minutes** that reorders EVERY managed hub in both
libraries (33–57 moves per library per run). Its logs name our hubs and give target slots:

```
Moving item custom.collection.1.576695 after predecessor recent.library.playlists
  {"sectionId":"1","currentPosition":43,"expectedPosition":69}
```

Position 69 is exactly where the "stranded" block began: the rows were being placed, not drifting. One sampled
window held 441 agregarr moves against Shortlist hubs. Shortlist re-applies its order at the end of every run and
at `sync.check_cron` (default 05:45, off-able): about two passes a night against agregarr's 48. So the
CONFIGURATION change is **the only thing that fixes the shelf**: exclude Shortlist's hubs from agregarr's
randomiser, stop that job, or turn `manage_shelf_order` (the master switch for handing the shelf to a co-managing
tool) off and let agregarr place our rows. The only sub-hour timers in the app are `jobs.drain` (60s) and
`jobs.sweep` (5m), and neither enqueues a privacy sync.

`privacy.sync` does not order the shelf (it sets `manage_shelf_order = False` for its pass). It once did, and with
`privacy.sync_cron` at `*/30 * * * *` (the current default) that put the placement phase through ~49 passes a
day: 200 hub-order writes in 24 hours against the nightly run's 5, all failing, for a position that only changes
when a row is built.

### Two real bugs meant we could only fight back once a night

Both are the §12 shape (a state change reported as done that never reached Plex), and silent: no log line, event
or report entry.

1. **`delivery_sections` was empty on every run with no users.** `build_indexes` answered two questions with one
   list: WHICH libraries rows live in, and WHETHER to walk their contents. With no users it returned `[]` for
   both, so `order_phase` iterated nothing and every `privacy.sync` was structurally incapable of ordering.
   Naming the sections is in-memory filtering; only INDEXING costs thousands of PMS reads, and that stays gated on
   users.
2. **The rows to move came from the run in progress.** A per-library `hub_anchor` override sent `order_phase` down
   a branch taking rows from `report.users[].placement_titles`, which holds only what THIS run delivered. A
   no-user run produced an empty map and issued no move; a full run dropped any paused, errored or skipped user's
   row. Now, when every row in a library resolves to the same anchor, they all move in one call that names no
   rows, so it cannot depend on who ran. Only genuinely diverging rows are partitioned, by the ledger's
   ratingKeys.

### The shelf-placement loop counted requests, not results

Whenever one row was out of place the loop chained `move(after=previous)` over EVERY row (47 unpaced PUTs in
344ms, ~27 re-asserting rows already in place) and logged `moved 47 row(s)` **without re-reading the shelf**. It
now plans against a local model of the live order, moves only what is out of place (19, not 47), RE-READS to
verify and retries what did not take, up to `_HUB_ORDER_ATTEMPTS` (`plex_pms.py`), followed by a verify-only pass.
It returns `verified`, and the audit records `warning` level when false (emitted by `run_persistence` for runs and
`_audit_hub_orderings` for the job handlers, which persist no run). A function that cannot tell "we asked" from
"it happened" let a shelf owned by another tool look like one we managed.

**Not established:** that Plex drops hub moves it answers 200 to. agregarr explains the observed shelf
completely, and live the 19 planned moves converged on the FIRST attempt. Do not cite a Plex bug without new
evidence.

### agregarr's convergence recovery re-promotes with Plex's defaults

`PlexHubManager`'s convergence recovery unpromotes a hub and re-promotes it via a bare `POST
/hubs/sections/<id>/manage?metadataItemId=<rk>` with no visibility parameters, so Plex applies its defaults,
`promotedToOwnHome=1` and `homeVisibility="all"`, to every collection it touches, including ones agregarr did not
create. Captured against a real PMS 1.43.3.10861 on a collection set to Friends'-Home-only:

```
BEFORE            own_home=False  homeVisibility='shared'
POST /hubs/sections/1/manage?metadataItemId=<rk>   -> HTTP 200
AFTER re-promote  own_home=True   homeVisibility='all'
```

Reported as [agregarr/agregarr#622](https://github.com/agregarr/agregarr/issues/622) (open when written). The
recovery ran 204 times in 24 hours on a large server; the same window put all 31 Kometa collections in one library
on `homeVisibility="all"`. The owner is the one account with no share filter (rule 5), so `promotedToOwnHome` is
the single surface a `label!=` exclude cannot cover, which is why `converge_phase` clears that flag on every run.
The exposure is the window between runs, not permanent; say it that way, not as a standing leak.

The maintained fork [bitr8/agregarr-dev](https://github.com/bitr8/agregarr-dev) fixes visibility (commit
`d6c3d89`: `syncUnifiedOrdering` calls `syncHubVisibility` after ordering) but does NOT stop agregarr reordering
the shelf; do not tell an owner the fork settles the shelf. Do not harden shipped copy beyond this capture without
a new one: it is a claim about someone else's software.

### Ownership for ordering accepts the marker

`collection.labels` is a per-collection re-read, and one that succeeds carrying no `<Label>` looks like an
unlabelled row (rule 4). Here that emptied the map and skipped the whole library in silence. Ordering only changes
a POSITION, so the invisible title marker alone is accepted as proof of ownership; rule 4's two guards exist
because a wrong answer there DELETES, and nothing in this path can.

### The lesson

A pass that does nothing must say so, and a pass that cannot check its own work must not claim success. Ask early:
**is something else writing to the same thing?** Read the other container's logs first.

---

## 20. Per-row run cost, not the person's whole-run total

The Rows tab once repeated a person's whole-run duration and token total under every row. `run_users.cost`
(migration 0069, nullable JSON) records what is known per row and what is not:

- `rows: {row_slug: {duration_ms, blocked_ms}}`: each row's own wall-clock time per iteration of the row loop.
  `duration_ms` INCLUDES `blocked_ms`, the wait acquiring `ctx.write_lock` at the delivery write (contended only
  above `run.concurrency` 1), so a row's own work time is `duration_ms - blocked_ms`.
- `setup_ms` / `pools`: the person's SHARED spend (history fetch and the candidate-gather pools built before the
  row loop). **All** AI spend happens here (curation runs in code, not the LLM), so tokens are reported **per
  pool, never per row**. Rows sharing media, sources and seeds share one pool; `pools[].rows` names every row
  slug that drew on it. A per-row token figure would be an allocation invented by the UI, so none is shown.
- `cost = NULL` means the run predates this and must render as "not recorded", never `0s`. No backfill: zeros
  would claim every historical run took no time.

`run_shared_rows.duration_ms` is already per-row (one shared row, one result).
