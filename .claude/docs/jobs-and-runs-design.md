# Runs, jobs and the delivery ledger

The rules behind the durable job queue, the converge pass and the ledger, and whether each state change reaches
Plex. Where this file and the code disagree, the code wins. Plex write rules are in
`.claude/rules/plex-safety.md`; "rule N" below means that file.

## Principles

1. **Reconcile, don't apply.** Desired state is a pure function of users, rows and settings. Every pass compares
   it with what Plex has and converges.
2. **Enumerate by ownership, never by run set.** Walk every `shortlist_*` collection, not tonight's users. Paused,
   disabled, partial and crashed then stop being special cases.
3. **Hiding needs no gate; deleting does.** Demoting only makes the server more private. Deleting needs a complete
   picture: if any read failed, demote and report.
4. **Keep the leak-safe order.** Retire any time; promote only after share filters are merged (rule 1).
5. **Read before writing, and write only on difference.** A nightly pass over hundreds of collections costs reads.
6. **One writer.** Writer jobs and engine runs both hold `jobs.plex_writer_lock()`. Checking `_plex_busy` alone
   only stops a job from starting during a run; a writer already mid-flight would keep merging filters.
   Every `JobKind` declares `writes_plex`. `sync.users` is a writer despite its name: it renames collections, and a
   rename landing mid-converge makes a live collection look orphaned. A route that writes to Plex itself takes the
   same lock, so a rename never runs beside a run or a writer job: while Plex is busy it is queued instead.
7. **Failures find the operator.** Anything that exhausts its retries raises a notification.
8. **An empty result is not evidence of absence.** A PMS mid-rebuild answers 200 with no collections, and plex.tv
   can answer 200 with no users. Anything that deletes or un-hides on "I looked and it wasn't there" needs a floor
   check on the lookup itself.

Owner decisions: pausing hides rows and keeps the collections; an orphan is deleted only on a complete picture; a new
account's filter is written the moment it is seen; runs and jobs stay separate.

## Runs

- Rows are delivered unpromoted, filters are merged, then rows are promoted. A run killed part way leaves its new rows
  off every Home, but a person's first row can be seen in the Collections tab until an exclude for it lands.
- On boot, an interrupted run is marked aborted and one `privacy.sync` is queued to write those excludes. A scheduled
  run also gets one `resume` run, for only the people it never reached (`missed_by_restart`), unless the owner had
  cancelled it; shared rows are not resumed. The boot `privacy.sync`
  runs to its end before the resume run starts; a failed pass stays queued and the run is resumed anyway. A resumed run is never
  resumed again, or a crash loop would re-curate the whole server each time.
- An interrupted run without `promotion_finished` in its stats (`EngineContext.on_promoted`) also queues one
  `run.promote` for the people it delivered to: merge every filter, check it, then promote, as `user.restore` does.
  Shared rows wait for the next run.
- `converge_phase` runs after promotion, over the Shortlist collections promotion did not reach. The owner has no share
  filter, so their Home is the one surface an exclude cannot cover: it clears `promotedToOwnHome` on everything except
  the owner's own row and shared rows set to show on Home. It takes a paused person's rows and switched-off shared rows
  off every surface.
- **Each account is read again just before its filter is written.** A pass reads the plex.tv roster once to find who
  needs a change, then can write for over a minute. Merging from that first read overwrote a share filter the owner
  edited in Plex Web meanwhile. The re-read fetches the whole list, so only accounts about to be written pay for it,
  and one read serves a few seconds of writes. If it fails, or no longer lists the account, that account is not
  written and the pass reports it like any failed write.

## Jobs

A job is a short, durable unit of maintenance in the `jobs` table. Its payload is data, never a closure, so it
survives a restart. The kinds are the `@handler` functions in `shortlist/server/services/jobs.py`.

- **Every kind must be idempotent.** `running` at boot means the process died mid-job, and startup requeues it.
- **The queue guarantees durability and retry, never order.** `_claim` steps over a job whose backoff has not
  elapsed. If B must not run before A, they are one job. `user.restore` merges filters and then promotes inside one
  handler for this reason: as two jobs, a failed merge would be skipped and the promotion would land without it.
- **A writer waits for another job, never for a run.** It skips while a run is in flight and caps the wait at
  `WRITER_LOCK_WAIT_S`, so a run never holds the writers behind it for its whole length.
- **A long job holds up only what cannot run beside it.** Drains overlap: the claim is locked, the work is not.
  Readers share `jobs.max_parallel_readonly` slots across drains. One drain at a time runs writers; another leaves
  its writers queued and returns, so a request never waits behind someone else's write, and the writing drain runs
  one more pass for them when it is done.
- **Losing the race to a run is not a failure.** The job goes back on the queue with its attempt returned.
- **Classify "not applicable" states.** Without that, an unfinished setup becomes three retries, a failed row and a
  notification every night.
- **`sync.history` only reads, but still waits for a run**, since both load the same Plex endpoints.
- There is no queue library because Celery, RQ and similar need Redis or Postgres, and Huey does not acknowledge
  finished tasks, so a crash loses the one in progress. APScheduler only triggers; the table is what survives.

## Mutation audit

For every state change, ask: does the Plex or plex.tv write actually happen, and when? The recurring defect here is
a screen or summary claiming something it never verified.

The kinds below name the Plex pass a change owes. A change saved through the API queues them as steps of one
`assistant.converge` job, so the Jobs page lists `user.hide`, `user.restore` and `row.reconcile` only as old history.

| Change | What reaches Plex |
| --- | --- |
| Shared row's audience changes, either way | `privacy.sync`. One collection, so only a filter write can hide it |
| Row deleted | `row.reconcile`; also `privacy.sync` for a shared row |
| Row disabled | `row.reconcile` |
| Per-person row's audience shrinks | `row.reconcile` for the people dropped |
| Row's days or seasons change, and every midnight | `rows.visibility`, which merges filters, then hides or promotes |
| Row switched between per-person and shared | `row.reconcile` and `privacy.sync` |
| Row's media or libraries narrowed | `stranded_sections` finds the libraries it left; only those are swept. An unreadable Plex removes nothing and queues `row.reconcile` with the scope the row left |
| Row name template changed | Renamed in place, keyed on the previous template |
| Person disabled | `user.cleanup` for each, then one `privacy.sync` |
| Person paused / unpaused | `user.hide` / `user.restore` |
| Person gone from the plex.tv roster | Turned off, history kept, then the disable path |
| Owner account demoted to shared | `privacy.sync`; it had no excludes while it was the owner |
| New account seen | `privacy.sync` straight away |
| `privacy.hide_shared_from_disabled` or `manage_sharing` flipped | `privacy.sync` |
| Run history cleared | Nothing. Reconciles do not depend on it |
| Placement, pin, mute and content settings | Next run only. They change what a row is, not who may see it |
| Backup restored | Nothing until the next pass. The response carries a `privacy_note`, because an older audience may be wider |

**`privacy.sync` is safe from any handler** because it merges every account's filter and creates, promotes and
delivers nothing. The one exception is an account the owner asked to be left alone (`manage_sharing`): the pass removes
the per-person excludes from that account. It keeps a restricted shared row's exclude, the only thing hiding that row
from them. Anything else that widens visibility from a handler needs its own argument.

**The roster sweep refuses a suspicious read.** An empty roster changes nothing. If half or more of the accounts would
go at once, it refuses and writes a `user.departed.refused` event. One person leaving always goes through. There are two
separate checks, and either can refuse alone: turning people off is measured against enabled people, and marking them
departed, which unlocks Remove and so loses history, against accounts not already marked departed.

**Uninstall** follows three ordering rules:

- Rows are switched off first, so a later failure lands on a Shortlist that will not rebuild them overnight.
- Collections are deleted before the excludes hiding them are restored, so nothing is briefly visible.
- It refuses while a run is in flight and holds the writer lock, or a filter pass would put excludes back.

An account the roster omits counts as departed only when `user_sync` had already recorded it gone. Otherwise it is
reported as unreachable and can be retried. An empty roster is reported, not refused: an owner who has removed every
share would otherwise never be able to uninstall.

**Safe mode is checked at the call site.** `PlexClient.promote` and `demote_all` have no dry-run branch, so anything
calling a `PlexClient` write method directly must check `ctx.config.dry_run` itself (rule 8).

**A hide Plex will not accept (#76).** plex.tv rejects a label filter on a managed account with a restriction profile,
and `older_kid` can still see collections. `unhidden_rows_visible_to()` reads that account's own view and reports what
it can see, comparing ratingKeys with the ledger, never titles. It does not block promotion, which would punish
everyone else for one account's Plex settings.

**The "Your requests" row removes itself (#127).** When nothing is left to show, its collection is deleted, because
leaving it would keep watched titles in it. That is gated on `RequestLedger.complete`: if any source failed to read, the
row is left alone, or one outage would remove everyone's row.

**A seasonal row never shows last season's collection (#137).** Three paths promote: a run's `_promote_phase`,
`rows.visibility` and `user.restore`. Each passes `pipeline.built_seasons`, and a collection recorded for another
season is hidden, never deleted. "This season" means the same season with a recorded day no further from tonight's
than the window is wide. Comparing the year instead was wrong for a moving date such as Diwali.

**Sweep deletes, share-filter writes, trims, demotions, orphan deletes and cleared verifications are audited as they
happen** (`EngineContext.on_write` → `run_persistence.WriteRecorder`), so a pass that raises or a process that is
killed keeps the record. Group-label writes and what was verified and flushed are read off the report at the end:
by `persist_report` for a run, and by `_audit_runless_pass` for a job that persists none, which commits before any
check that can raise (rule 10).

## The delivery ledger

`deliveries` maps (row, person, library) to the Plex ratingKey last delivered there. It answers "which collection is this
row?", which a title cannot: a `{top_seed}` row renders differently every night, and all of a person's rows share one
label. Reconciles use it together with the latest run's breakdown and the rendered template, since each covers what
the others miss. Rows delivered before migration 0045 have no entry, and there is nothing to backfill from.

- **A ratingKey narrows a search, never widens ownership.** Candidates still come from
  `find_owned_collections(section, shortlist_<user>)`, so a stale key cannot reach another person's row (rule 4).
- **Entries go only after a real removal**, and only for the libraries actually swept. A dry run leaves them alone.
- **Keyed by slug, not foreign key.** The row it describes is usually the one being deleted.

### Row identity

Delivery decides whether a collection is this row under an old title in this order: an exact title match; the
ledger's ratingKey (`delivered_key`); then `sole_row`, a count that is only safe when the person has one row.

- **Ask what the person has, not what the run builds.** `should_build` is a scope filter. Every row has its own
  schedule, so nearly every run is scoped. Deriving `sole_row` from the run's rows once rebuilt row B's collection as
  row A.
- **Count muted rows too.** A muted row whose title cannot be rendered keeps its collection.
- **Never remove by a title that cannot be rendered.** Muting one `{top_seed}` row deleted whichever row
  held that name. The guard is in `remove_row`, per library.
- **Another row's collection is never a match**, even when it wears this row's title: `_deliver_one` leaves out the
  keys the ledger and this run give the person's other rows. A row with no collection of its own is then skipped in
  that library, because creating a second collection under the title would share its Plex tag.
- **A ledger key never selects another row's name.** When the collection it points at wears a name only another of the
  person's rows builds under, delivery does not retitle it (if that row records no collection there) and removal does
  not delete it (`titles_only_others_build`).
- **A key two rows claim is dropped**, and a key this run already delivered to is withheld, because Plex reuses
  ratingKeys.

## Sharing the Recommended shelf

Other tools reorder it too. Agregarr's "Randomize Home Order" job runs every 30 minutes against our one or two passes a
night, so when rows will not stay put, look at the other tool first. The fix is configuration: exclude Shortlist's
rows there, or turn `manage_shelf_order` off.

- `privacy.sync` never orders the shelf. It runs often, and a position only changes when a row is built.
- Ordering re-reads the shelf to verify and reports `verified`. A 200 from Plex means "asked", not "done".
- Some Agregarr versions re-promote a collection with Plex's defaults, which puts it on the owner's Home until the next
  converge ([agregarr#622](https://github.com/agregarr/agregarr/issues/622)).
- The invisible title marker alone proves ownership for ordering, because a wrong answer there only moves a row.
