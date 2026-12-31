---
paths:
  - "shortlist/**"
  - "tests/**"
---

# Plex safety rules

These rules govern every code path that writes to a Plex server or plex.tv. The write ordering in rule 1 is the
only thing between a row and the wrong viewer: a run spot-checks a few accounts and reports, but nothing blocks a
write or takes a leaked row down.

Before changing the code a rule governs, read its section in `.claude/docs/plex-safety-evidence.md` (measurements,
fixtures, history). Before touching any handler that changes who can see what, follow the `privacy-change` skill.

1. **Leak-safe write ordering.** A person's row must never be visible to anyone else before the exclude that
   hides it exists. Every run: (a) sweeps rows Plex cannot hide (wrong type for their library) first, (b) delivers
   every row unpromoted, (c) merges the `label!=shortlist_<userslug>` excludes into every account's share filter,
   and only then (d) promotes rows onto shared Home. Never promote a row before its excludes are merged.
   - Group labels: a person's private row carries their 7 `shortlistgroup_<bit>_<value>` labels, written in the
     same label write as `shortlist_<slug>`. A row whose group labels do not persist is deleted, like one whose
     person label does not: once filters are trimmed, those labels are the row's only hiding. The code that labels
     a row and the code credited for it come from the same value.
   - Unpromoted is not invisible: a shared account sees a hidden collection in the library's Collections tab
     until the exclude is on its filter. So before (b) builds anything, `_exclude_first_rows` merges and flushes, in
     one pass, the exclude of every row this run may create (`_new_rows`): each person with no row on the server
     into every other account, each new shared row into every account outside its audience (and, with
     `hide_shared_from_disabled`, every disabled account). Never move that pass, or its flush, after a delivery. It
     never removes another person's label, and writes nothing about a new row to that person's own filter.
   - An exclude written before its label exists hides the row from the moment the label goes on. Until then nothing
     hides it, so a row is labelled straight after it is created, with nothing in between.
   - The merge runs again as each new row's first library is written (created, labelled, browse-hide and poster
     set), inside the same hold of the write lock, so no other collection is written in between. It covers a first
     pass that failed and a label Plex stored under another name, and admits the row to its owner's allow list.
     Step (c) still runs at the end, reads every filter fresh, and gates promotion.
   - While a person is still on the server, their name comes off other accounts' filters only in `_trim_phase`
     (an account set to `manage_sharing=0` aside, rule 3): only where the account's verified group excludes would
     hide their row, and, when they have no row, only when the server listing, this run and the ledger all show none
     (a listing can answer 200 with rows missing). Once they have left, step (c) prunes it, but only when a complete,
     non-empty read of the collections shows no row of theirs by label or by title marker. Leaving alone is never
     enough.
   - A new Plex account's filter is empty, so it lists every row until one is written. Before (a), every run writes
     the group excludes to each account whose filter enforces nothing of ours (`_hide_rows_from_new_accounts`) and
     sends them again after `NEW_ACCOUNT_RESEND_S`. That earns no credit, settles no flush and replaces no step above.
     The docs tell owners to put `shortlistgroup_0_0` and `shortlistgroup_0_1` on invites: never rename those two.
   - A run with no users (`engine_run(ctx, [])`) still sweeps and merges. It only ever makes the server more
     private; it never creates or promotes.
   - A "Your requests" row is removed from a library (`remove_row`, under the write lock) when the person has
     nothing ready there, and only when every request source was read in full (`RequestLedger.complete`). A
     source outage reads as "nothing requested" for everyone and must never take everyone's row down.
   - A "From your watchlist" row is removed the same way, gated per person: only when that person's own
     watchlist read finished (`WatchlistLedger.complete_for`). A read that never ran or raised never removes.
     Seerr answers a failed plex.tv read with an empty watchlist, so a read where everyone came back empty and two
     or more of them had a row is treated as incomplete (`distrust_an_all_empty_read`). A plex.tv failure for one
     person still removes their row until the next run; that is accepted.

2. **Snapshot first.** Before the first restriction mutation for a user, persist a `restriction_snapshots` row
   with their current filters. It is the record of what was there before. Uninstall does not write it back: it
   takes our excludes and our allow labels out of each account's current filter (`restore_user_restrictions`),
   leaves every other condition byte-identical, and uses the snapshot only to decide whether an allow value was
   ours. A filter that cannot be read is reported, never overwritten.

3. **Merge, never rebuild.** Share-filter writes are read-modify-write: parse the account's current
   `filterMovies`/`filterTelevision`, add our `shortlist_*` excludes, and leave every other condition
   byte-identical. Never build a filter string from scratch.
   - Placement: a real PMS reads `|` as OR and `&` as AND, so an exclude joined by `|` hides nothing and also
     switches off the owner's own condition, while plex.tv stores it without complaint. Our labels may only sit
     in a `label!=` clause that no `|` joins and that has no `|` anywhere after it in the filter: fold into such a
     clause if one exists, otherwise append a new clause with `&`. Never fold into a `|`-joined clause and never
     append with `|`. The merge moves any label of ours it finds misplaced (that only hides more).
   - It refuses a filter with a literal `&` inside one of the owner's labels (Plex fails that account's Home
     with HTTP 500) and reports the account in `unreadable_filters`. That is not a promotion blocker: one
     account's label must not take everyone else's rows off Home.
   - Lost writes: PMS applies a filter change only when plex.tv pushes it a notice, and a write a few seconds after
     the previous one gets none (stored on plex.tv, never applied). Every filter-write pass ends with a flush
     (`filter_flush`): wait out the gap, then re-send one written account's filter unchanged. That a flush is owed
     is recorded durably before the write and cleared only by a flush; a pass that starts owing flushes before it
     promotes.
   - Group excludes earn credit (let a person label be left out or trimmed) only from a check on the server: a
     sentinel collection absent from that account's own collections listing while present for the owner, recorded
     per account and code. plex.tv's copy of a filter never earns credit, and neither does the write that adds them.
   - The trim is the second write that widens what an account sees. It removes only person labels the account's
     verified group excludes cover, only on a run after the one that verified them, one canary account first, then
     the rest. The account's record is deleted before the write and stored again only after a clean check; after
     a flush and the apply wait it lists as each trimmed account, and any other person's row in
     view is put back, re-checked, and clears that account's record. The merge never removes a covered person label.
   - Presence is not proof. Every "is this row hidden" check asks `unenforced_excludes`, never "is the label in
     the string".
   - Allow lists: `privacy.admit_own_rows` adds the account's own row label as one more alternative in every
     allow group that would hide that row (`label=Kids` → `label=Kids,shortlist_me`; `contentRating=G` →
     `contentRating=G|label=shortlist_me`). It touches that one label and nothing else; every other allow value
     stays byte-identical, and our label is never left alone in a clause (Plex Web re-saves what its form shows,
     so a lone label of ours would hide the whole library once the owner removed theirs). This admits the
     collection, not its titles: members carry no `shortlist_*` label. What fills the row is picking only titles
     the account can see (`RowPolicy.visible`, read with that account's token via `PlexClient.visible_to`). Keep
     `admit_own_rows` anyway: the write is additive and harmless.
   - `privacy.plan_share_filter` admits before merging and repeats until nothing changes, so a `|` of ours never
     follows the merge's `&`, and a filter with a misplaced label of ours settles in one write. Our allow label comes
     out only when the row is gone, and only on a complete collections enumeration. A renamed person's old label
     stays in their allow list; it shows them nothing.
   - `users.manage_sharing=0` ("leave this account's sharing alone") makes the run remove our excludes from that
     one account with `privacy.clear_our_excludes`: it takes out our per-person `shortlist_*` exclude values and
     keeps the exclude of a shared row whose audience the owner restricted (nothing else hides that row). It leaves
     allow values (our own label included) alone, and byte-preserves everything else. While Shortlist is
     installed it is one of the two writes that widen what an account sees (the other is the trim, above); it is
     per-account, owner-chosen, and never touches another account's filter. It takes no snapshot, because by then the
     filter holds our labels and a snapshot would record them as the user's original setting.

4. **Touch only what we own.** Only collections labelled by Shortlist (`shortlist_*`) may be modified or deleted.
   Skip everything else; Kometa and other tools manage collections on the same servers.
   - The one exception is shelf position. `PlexClient.place_rows` rewrites the position of every promoted hub
     on a library's Recommended shelf, foreign hubs included, because Plex's only safe inserts are "top" and
     "after the last hub": about 50 midpoint inserts exhaust the float order, after which Plex answers 200 and
     applies nothing, for every client. A foreign collection's items, title, labels, artwork and promotion flags
     stay untouched, and foreign hubs keep their order relative to each other, moving only as far as seating our
     rows among them requires. The exception covers position and nothing else. A row of ours whose anchor is
     unusable is treated as foreign: left in place, not dropped. Do not extend this exception by analogy.
   - Trailer clips are ours too, and are items, not collections. A clip's file is deleted or written over only when
     `trailer_files` records it, its folder holds the `.shortlist-trailers` marker, and its content is a clip Shortlist
     made (`services/trailers/files.py`); any other file there is left alone. The one clip deleted without a record is
     a leftover of an earlier install, when the owner turns the row on: the marker and the content must still match.
   - On a clip's item Shortlist writes the added date, release date, year, ratings, sort title and the
     `trailer-placeholder` label (`hold_back`), and marks a play unwatched for the person who played it
     (`services/trailers/played.py`). When the real title joins that item, `release_item` unlocks those fields and has
     Plex fill them in again, only on an item that reads as held back.
   - Clips go in the owner's own libraries. The only library setting written is the folder list: Shortlist adds its
     own clips folder and takes that one out again, keeping every other folder, and never makes or deletes a library.
   - Every row also carries a constant `shortlist` label, additive and naming nobody, so other tools can exclude all
     of ours with one entry.
   - The group prefix is `shortlistgroup_`, deliberately not `shortlist_`, so no owner lookup reads it as a person.
     The privacy sentinel carries no person label; it is ours by its title prefix and random suffix plus its labels,
     and an empty label read on it is confirmed before any delete, as below.
     Anything that resolves an owner from a label matches `shortlist_` with the underscore: matching `shortlist`
     alone yields an empty slug, so every row classifies as an orphan, and orphan handling deletes.
   - An empty label read never authorises a delete. A real PMS lists collections without labels; plexapi
     re-reads each one, and a re-read that succeeds with no labels looks exactly like an unlabelled row, while
     `delete_owned_collection` accepts the title marker alone as ownership. So: per collection, confirm with a
     fresh read (`PlexClient.confirm_unlabelled`) before deleting, and leave it alone if that read fails; in
     aggregate, if rows of ours exist and not one reads as labelled, treat it as a failed read and delete nothing.
   - Uninstall removes every row of ours, so there the title marker alone authorises the delete, whatever the
     labels say. After deleting it lists the collections again, and restores no share filter while a labelled or
     marked row remains.

5. **Owner and managed users.** Never restrict the server owner (Plex can't; skip, don't error). Never modify a
   managed user's restriction profile (parental controls).

6. **Throttle plex.tv adaptively.** Writes run at a floor pace (`plextv.throttle_s`, default 0). On a 429 the
   pace jumps to at least 1s, doubles up to 30s, and eases back toward the floor on each clean write. Don't
   reinstate a fixed 1 write/s floor. Runs must be resume-safe: a crash mid-run never leaves a half-applied user.

7. **Scaffolding cleans up in `finally`.** Any temporary artifact created on a real server (a probe collection,
   a canary filter change) is removed or restored in a `finally`, even when the operation fails.

8. **Dry run everywhere.** Every write path takes `dry_run` and logs the would-be diff instead.

9. **Secrets.** Plex tokens and LLM keys are encrypted at rest (Fernet, `/config/secret.key`), never logged,
   never in exception messages, and redacted in the UI after save.

10. **Audit everything.** Every write, real or dry run, emits a structured `events` row with the diff, so "what
    changed on whose share at 03:31" is always answerable from the UI.

11. **Fixture-backed assumptions.** Any new assumption about PMS or plex.tv response shapes gets a recorded
    fixture in `tests/fixtures/` from a real server response.
