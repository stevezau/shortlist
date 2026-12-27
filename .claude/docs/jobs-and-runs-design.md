# Runs, jobs and the delivery ledger

Decisions and traps the code doesn't show. Where this file and the code disagree, the code wins. "Rule N" means
`.claude/rules/plex-safety.md`.

## Principles

1. **Reconcile, don't apply.** Desired state is a pure function of users, rows and settings.
2. **Enumerate by ownership, never by run set.** Walk every `shortlist_*` collection, not tonight's users.
3. **Hiding needs no gate; deleting does.** If any read failed, demote and report.
4. **Keep the leak-safe order** (rule 1).
5. **Read before writing, and write only on difference.**
6. **One writer.** Writer jobs, engine runs and routes that write to Plex hold `jobs.plex_writer_lock()`; checking
   `_plex_busy` alone misses a writer already mid-flight. `JobKind.writes_plex` defaults to true. `sync.users` is a
   writer despite its name: it renames collections, and a rename mid-converge makes a live one look orphaned.
7. **Failures find the operator** through a notification.
8. **An empty result is not evidence of absence.** A PMS mid-rebuild answers 200 with no collections, and plex.tv
   can answer 200 with no users. Anything that deletes or un-hides needs a floor check on the lookup.

Owner decisions: pausing hides rows and keeps the collections; an orphan is deleted only on a complete picture; a
new account's filter is written the moment it is seen; runs and jobs stay separate.

## Runs and jobs

- After a restart mid-run, the scheduled run is resumed once, only for people it never reached. A resumed run is
  never resumed again, or a crash loop would re-curate the server each time.
- **Read each account again just before writing its filter.** A pass can run for over a minute, and merging from
  its first roster read overwrote edits the owner made in Plex Web.
- **Every job kind must be idempotent**: a job still `running` at boot is requeued.
- **The queue guarantees durability and retry, never order.** If B must not run before A, they are one job, as
  `user.restore` merges filters and then promotes.
- A writer never waits for a run: it goes back on the queue with its attempt returned.
- A "not applicable" state (unfinished setup) is a result, not a failure, or it notifies every night.
- `sync.history` only reads but waits for a run, since both load the same Plex endpoints.
- No queue library: Celery and RQ need Redis or Postgres, and Huey loses the task in progress on a crash.

## Mutation audit

For every state change, ask: does the Plex or plex.tv write happen, and when? The recurring defect is a screen or
summary claiming something it never verified. An API change queues these as steps of one `assistant.converge` job.

| Change | What reaches Plex |
| --- | --- |
| Shared row's audience changes, either way | `privacy.sync`: one collection, so only a filter write can hide it |
| Row deleted | `row.reconcile`; also `privacy.sync` for a shared row |
| Row disabled | `row.reconcile` |
| Per-person row's audience shrinks | `row.reconcile` for the people dropped |
| Row's days or seasons change, and every midnight | `rows.visibility`: merges filters, then hides or promotes |
| Row switched between per-person and shared | `row.reconcile` and `privacy.sync` |
| Row's media or libraries narrowed | Only the libraries left are swept; if Plex can't be read, `row.reconcile` is queued with the old scope |
| Row name template changed | Renamed in place, keyed on the previous template |
| Person disabled | `user.cleanup` for each, then one `privacy.sync` |
| Person paused / unpaused | `user.hide` / `user.restore` |
| Person gone from the plex.tv roster | Turned off, history kept, then the disable path |
| Owner account demoted to shared | `privacy.sync`: it had no excludes while it was the owner |
| New account seen, by its joining message (`services/people/new_accounts.py`) or the roster sync | `privacy.sync`, which hides every private row from it before the sweep |
| `privacy.hide_shared_from_disabled`, `privacy.group_labels` or `manage_sharing` changed | `privacy.sync` |
| Run history cleared | Nothing: reconciles don't depend on it |
| Placement, pin, mute and content settings | Next run only: they don't change who may see a row |
| Backup restored | Nothing until the next pass; the response's `privacy_note` warns of older, wider audiences |

- **`privacy.sync` is safe from any handler**: it creates, promotes and delivers nothing. Its one widening is for a
  `manage_sharing=0` account, whose per-person excludes it removes (a restricted shared row's exclude stays).
  Anything else that widens visibility from a handler needs its own argument.
- **The roster sweep refuses a suspicious read**: an empty roster, or half or more of the accounts leaving at once.
- **Uninstall** switches rows off first, deletes collections before restoring the excludes that hide them, refuses
  during a run and holds the writer lock. An account the roster omits counts as departed only if already recorded
  gone. An empty roster is reported, not refused, or an owner who removed every share could never uninstall.
- **Safe mode is checked at the call site.** `PlexClient.promote` and `demote_all` have no dry-run branch (rule 8).
- **A hide Plex won't accept (#76)**: plex.tv rejects label filters on a managed account with a restriction
  profile, yet `older_kid` still sees collections. `unhidden_rows_visible_to()` reports what that account sees, by
  ratingKey from a fresh read, never by title or ledger. It does not block promotion: that would punish everyone
  for one account's settings.
- **The "Your requests" row is removed when empty (#127)**, or watched titles would stay in it, and only when
  `RequestLedger.complete`, or one source outage would remove everyone's.
- **A seasonal row never shows last season's collection (#137).** Every path that promotes passes
  `pipeline.built_seasons`; a collection for another season is hidden, not deleted. Comparing by year was wrong for
  moving dates such as Diwali.
- **Audit writes as they happen** (`EngineContext.on_write`), so a killed process keeps the record.

## The delivery ledger

`deliveries` maps (row, person, library) to the ratingKey last delivered. A title can't answer that: `{top_seed}`
rows change nightly and a person's rows share one label. Rows delivered before migration 0045 have no entry.

- **A ratingKey narrows a search, never widens ownership** (rule 4).
- **Entries go only after a real removal**, only for the libraries swept, never on a dry run.
- **Keyed by slug, not foreign key**: the row it describes is usually being deleted.

### Row identity

Delivery matches a collection to a row by exact title, then the ledger's ratingKey, then `sole_row` (safe only when
the person has one row).

- **Ask what the person has, not what the run builds.** Most runs are scoped; deriving `sole_row` from the run's
  rows once rebuilt row B's collection as row A.
- **Count muted rows too**: a muted row keeps its collection.
- **Never remove by a title that can't be rendered**: muting one `{top_seed}` row deleted whichever held the name.
- **Another row's collection is never a match**, even under this row's title. A row with none of its own is then
  skipped in that library, since a second collection under the title would share its Plex tag.
- **A ledger key never selects another row's name**: no retitle and no delete (`titles_only_others_build`).
- **A key two rows claim is dropped**, and a key already delivered to this run is withheld: Plex reuses ratingKeys.

## Sharing the Recommended shelf

If rows won't stay put, check other tools first (Agregarr's "Randomize Home Order" runs every 30 minutes): exclude
Shortlist's rows there or turn `rows.manage_shelf_order` off.

- `privacy.sync` never orders the shelf.
- A 200 from Plex means "asked": ordering re-reads the shelf and reports `verified`.
- Some Agregarr versions re-promote a collection with Plex's defaults until the next converge
  ([agregarr#622](https://github.com/agregarr/agregarr/issues/622)).
- For ordering only, the invisible title marker proves ownership: a wrong answer just moves a row.
