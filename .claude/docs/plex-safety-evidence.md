# Plex safety: evidence behind the rules

The rules are in `.claude/rules/plex-safety.md`, with the same numbers. This file holds the measurements,
fixtures, issue numbers and owner decisions behind them. Read a rule's section here before changing the code it
governs. Fixtures are in `tests/fixtures/`.

Owner decision: the automatic Privacy Check and write gate that verified hiding before each write was removed.
Rows are still made private by the share-filter excludes, and the write ordering in rule 1 is the only guarantee.
A run spot-checks one account of each type (`_verify_filters_enforced`) and reports on the Privacy page. It blocks
nothing, so a row can be visible to the wrong person until someone acts on the report.

## 1. Leak-safe write ordering

Every run: (a) sweep rows Plex cannot hide (wrong type for their library), (b) deliver every row unpromoted,
(c) merge `label!=shortlist_<userslug>` excludes into every account's share filter, (d) promote onto shared Home.

Unpromoted is not invisible. Collection mode "hide" keeps a row out of library browse, but a shared account still
sees it in the library's Collections tab until its exclude is on that account's filter
(`pms_collections_tab_filter_visibility.json`). Rows of people who already have one were excluded by an earlier
merge. A new row was not, so `pipeline.py:_exclude_first_rows` merges its exclude ahead of step (c), additively and
under the write lock:
- Before anything is built, for everyone in the run who has no row on the server, and for each shared row it will build
  that is not there: one pass of writes and one flush, however many are new. An exclude works before its label exists
  (2026-12-28, PMS 1.43.6, `pms_exclude_before_label_exists.json`: written for a label that had never existed, it hid
  the row in the first listing after the label went on, and nothing had to be sent again). The labels are predictable.
  - An exclude for a row that is then not built stays, so nothing is rewritten on later nights: a person's is pruned
    only once they have left, a shared row's only once it is gone from the config too. Where group labels cover
    the account, `_trim_phase` takes the person's label out with the rest, crediting the group labels their row
    would carry, since each name left behind slows Home (see group labels below). Only for someone the listing,
    the run (`stored_labels`) and the ledger all show without a row: a listing can answer 200 with rows missing.
  - The person's own filter is left alone. An allow list would be given their label now and lose it again at the end
    of every run that builds them no row.
- Again as soon as a new row's first library is written (created, labelled, browse-hide and poster set), inside the
  same hold of the write lock. It reads every filter fresh and normally writes nothing. It covers a first pass that
  plex.tv failed or a label Plex stored under another name, and admits the row to its owner's allow list.

Creating a collection and labelling it are two requests, and nothing can hide it in between (about 9 s on a large
library).

Until 2026-12-28 only the last of these existed. Each new person then cost a 35 s flush under the write lock, and a new
shared row was listed for about 100 s on a server with 48 accounts. Step (c) still runs at the end, reads every filter
fresh, and gates promotion.

**An account that has just joined (2026-12-27, PMS 1.43.6, #327).** plex.tv gives a new share an empty filter and
Plex has no default to change, so it lists every row: 240 private rows 1.2 s after joining, on a test account of the
owner's. The three previous joiners waited 5.6, 8.1 and 19.5 minutes for the scheduled `privacy.sync`.
- plex.tv pushes the PMS `notifySharingChange` within 0.1 s of a join, a removal and a filter write. The PMS
  logs it at DEBUG, readable on the notification socket with `filters=log` (`pms_sharing_change.json`; about 7 lines
  and 2 KB a second). `/api/users` already listed the account 0.7 s after joining.
- The PMS re-reads its accounts as someone joins. A filter written 1.4 s after joining got its message and was still
  never applied, so the PMS ignores a message that follows its last re-read by seconds. The same write about 14 s
  later applied within 1.5 s. Hence `NEW_ACCOUNT_RESEND_S`.
- With `shortlistgroup_0_0` and `_0_1` already excluded when the account joined, it never listed a private row. The
  docs tell owners to put those two names on invites, so they can never change.
- With the fix running on that server, the same account joined with an empty filter. The app queued its sync after
  5.0 s and wrote the group excludes at 8.6 s, 2.5 s after the PMS re-read its accounts: not applied. The re-send
  applied 20.8 s after the join, so the 240 private rows were listed for 13.5 s. The shared rows limited to others went
  at 41 s, with the merge. Nobody else's filter changed. The 5.0 s is `CHECK_EVERY_S`, started by the test's own
  filter write just before the join.
- Not measured: whether the message comes when an invite is sent or when it is accepted. A managed Home account, the
  one tested, has no accept step. A bare account is found either way once `/api/users` lists it.

So every run starts with `pipeline.py:_hide_rows_from_new_accounts`: the group excludes, which need no read of the
server, on each account whose filter enforces nothing of ours. Its re-send is not the flush, which stays owed, and the
account's group verification is cleared first: someone who left and came back would otherwise be credited from the
write just made. Step (c) still runs.

A run with no users (`engine_run(ctx, [])`) still sweeps and merges. It only makes the server more private.

A "Your requests" row is removed (`plex/delivery.py:remove_row`, under the write lock) only when every request source
was read in full (`RequestLedger.complete`). A source outage reads as "nothing requested" for everyone and must
not take everyone's row down.

## 2. Snapshot first

A `restriction_snapshots` row is persisted before the first restriction mutation. It is the record of what was
there before.

**Uninstall takes our values out; it does not restore the snapshot (2026-12-25).** A snapshot restore wrote whole
fields back, so a restriction the owner added after installing (`contentRating!=R` for a child) was removed and the
account saw more than the owner allows. `privacy.restore_user_restrictions` now plans from the account's current
filter, read just before the write: every `shortlist_*` and `shortlistgroup_*` exclude comes out of
`filterMovies`/`filterTelevision`, and every `shortlist_*` allow value the snapshot does not hold (all rows are
deleted by then, so a leftover lone allow value would hide the whole library). Everything else stays byte for byte,
the other three fields are never written, and a filter that cannot be read is reported, not overwritten.

**A write that raised is read back once** (`privacy.put_filters`): plex.tv can store a PUT whose reply times out,
and the next pass would then write nothing, leaving the change out of the audit log.

## 3. Merge, never rebuild

**Placement of excludes (#116, owner decision).** A real PMS reads `|` between conditions as OR and `&` as AND
(`pms_share_filter_boolean_semantics.json`). `contentRating!=R|label!=shortlist_x` hides nothing of ours and
switches off the owner's own rating exclude, and plex.tv stores it without complaint, so every read-back passes.
Our labels may only sit in a `label!=` clause with no `|` joining it or anything after it. Fold into such a clause
if one exists, otherwise append a new one with `&`. The merge moves any of our labels found in a bad position
(that only hides more).

A filter with a literal `&` inside one of the owner's labels is refused, because Plex fails that account's Home
with HTTP 500. The account is reported in `unreadable_filters` and is not a promotion blocker: one label name must
not take every other person's rows off Home (#14's shape).

Every "is this row hidden" check asks `plex/privacy.py:unenforced_excludes`, never "is the label in the string".

**Allow lists (#115).** The original premise was that an account with an "allow only" list cannot see its own
rows, so `privacy.admit_own_rows` adds the account's own row label as one more alternative in each allow group
(`label=Kids` becomes `label=Kids,shortlist_me`; `contentRating=G` becomes `contentRating=G|label=shortlist_me`).
That premise did not hold, and the write does not fill the row. Measured on a managed account, PMS 1.43.3.10793,
with `label=recommended` matching 11 of 9,991 movies: a share filter matches items by label, and a row's member
titles carry no `shortlist_*` label, only the collection does. Admitting the label admits the collection and none
of its 30 members, so the account saw an empty row. The collection also stayed visible with no label admitted at
all. That measurement planted the allow list on a row built before it and never re-ran, so its "0 of 30" came from
a stale row (found 2026-09-28).

What fills the row is picking: `RowPolicy.visible` limits every row to titles the account can see, read with that
account's own token (`PlexClient.visible_to`). The allow-label write stays because it is additive and harmless.

Details of that write:

- A PMS groups a filter as `&`-separated groups of `|`-separated alternatives
  (`pms_share_filter_allow_lists.json`). A label added to only one of two ANDed groups leaves the row hidden, so
  it goes into every group that would hide the row.
- It touches that one label only. Every other allow value (a shared row's label, a sibling's row) is the owner's
  and stays byte-identical.
- Our label is never left alone in a clause. Plex Web re-saves what its form shows, so an owner who removes
  "Kids" but not our label would hide the whole library.
- `privacy.plan_share_filter` admits before merging and repeats until nothing changes, so the merge's `&` is never
  followed by a `|` of ours, and a filter damaged by the pre-#116 merge settles in one write.
- The label comes out only when the row is gone, and only on a complete collections enumeration.
- A renamed person's old label stays in their allow list. It shows them nothing, because the excludes still hide
  every row that is not theirs, and uninstall removes it.
- `clear_our_excludes` leaves allow values alone, our own label included: the owner may have typed it, and it
  hides nothing from anyone.

**Leave sharing alone (`users.manage_sharing=0`, discussion #92).** `privacy.clear_our_excludes` removes our
per-person `shortlist_*` exclude values from that one account and byte-preserves everything else, including the
owner's own `label=` allow list and `label!=` entries. The exclude of a shared row whose audience the owner
restricted stays: nothing else hides that row, and the next run skips this account (`_plan_clear`). It is one of
two writes that widen what an account sees (the other is the group-label trim, below). It is per-account, owner-chosen, and never touches another account's filter, so every other account still excludes that
person's row. It takes no snapshot: the account already carries our labels, was snapshotted before the first
merge, and a new snapshot would record our own labels as the user's original setting (rule 2).

**Group labels (2026-12-12).** Each excluded label costs a shared account about 28 ms per first load and 15 ms per
repeat load, on Home and on each library tab, linearly (8, 49 and 99 labels measured on one managed account:
Home first load 0.83, 2.07 and 3.79 s). Labels carried by collections cost nothing measurable. So every private
row carries 7 `shortlistgroup_<bit>_<value>` labels for its owner's code, and an account excludes the 7 opposite
values (or `_0_0` and `_0_1` with no code). The prefix deliberately does not start with `shortlist_`: every owner
lookup reads any `shortlist_*` label as a person. Batch label edits on `/library/sections/<id>/all?type=18` add and
remove only the named labels (`tests/fixtures/pms_collection_label_batch_edit.json`).

**Lost filter writes (2026-12-12, PMS 1.43.6).** PMS applies a share-filter change when plex.tv pushes it a notice,
then re-reads every account ("MyPlex: updating with N access tokens"). A write about 4 s after the previous one got
no notice and was never applied, three times out of three, once narrowing and twice widening; plex.tv still showed
the new value. Writes 8, 15, 25, 34 and 40 s apart all applied. An identical re-PUT of a filter makes PMS catch up on
every account. Hence the flush after every filter-write pass (`models.FLUSH_GAP_S`), and hence plex.tv's copy
of a filter never earns credit for group excludes: only a sentinel collection absent from the account's own
collections listing does (`group_labels.verify_and_trim`).

**The merge starts from a read made just before the write.** `sync_user_restrictions` and `clear_our_excludes` plan
from the pass's one roster read, the trim from the read after the merge, and an account that needs a write is read
again (`PlexTvClient.current_user`) and planned again from that copy. Without it, a filter the owner edited in Plex
Web during the pass was overwritten with a merge of the old value. plex.tv returns the whole list each time: 0.7 to
1.8 s with 51 accounts (2026-12-22). So the last list read, by any step, serves every account not written since for
`CURRENT_USERS_REUSE_S`, which is also how long an edit can still be missed. Most passes on that server write 0 to 3
accounts; one that changes everybody writes about 50, and so can the pass that hides new people's rows before they are
built while accounts are not yet group-verified, under the write lock. An account the second read leaves out blocks promotion: a partial list looks
the same as someone leaving. One write keeps one read for several accounts: undoing a leaking trim, where speed
matters more. Uninstall reads each account again (`get_user`) before its write.

## 4. Touch only what we own

**Shelf position exception (owner decision).** `PlexClient.place_rows` rewrites the position of every promoted
hub on a library's Recommended shelf, foreign hubs included. Plex offers no other way: the only inserts that do
not halve a float gap are "to the very top" and "after the hub currently last", and about 50 halvings exhaust
double precision. After that Plex answers 200 to every move and applies none, for every client including Plex
Web. Measured on a real server: one top-rebuild collapsed 72 of 94 hubs onto the single value `1000`. Arranging
the shelf from the bottom avoids that and necessarily moves the backbone. The exception covers position only.
Foreign hubs keep their order relative to each other. A row of ours whose anchor is unusable is treated as
foreign: left in place, not dropped. Anything beyond position needs its own decision; do not extend it by
analogy.

**Constant `shortlist` label.** Every row carries it beside `shortlist_<userslug>`, so a co-managing tool can
exclude all of ours with one entry. Owner resolution must match `shortlist_` with the underscore. Matching
`shortlist` alone gives an empty slug that is in no roster, so every row classifies as an orphan, and orphan
handling is the one path here that deletes. Pinned by
`test_pipeline_privacy_order.py::TestOrphanDeletion::test_the_constant_label_does_not_turn_a_live_row_into_an_orphan`.

**An empty label read never authorises a delete.** A real PMS returns no `<Label>` children in the collections
listing (`pms_collections_listing.json`). Labels arrive from a batched read of the listed collections
(`PlexClient._with_labels`, `pms_collections_batch.json`). Where that has none, plexapi re-reads the collection
behind `collection.labels`. The orphan sweep and the converge pass read them the same way but never from the run's
cache (`PlexClient.read_collections`). On a real server (28 December 2026) the batch gave all 557 collections the
subtype, key and library the listing gives. Uninstall's row deletion re-reads every one. A failed re-read raises.
The dangerous case is a re-read that succeeds with no `<Label>`, which looks exactly like an unlabelled row. Every row carries the invisible title marker and
`delete_owned_collection` accepts the marker alone as ownership, so one empty read would delete every row on the
server while the run reported success.

Two guards, because one is not enough:

- Per collection: confirm with a fresh read (`PlexClient.confirm_unlabelled`) before deleting. A failed read means
  leave it alone.
- In aggregate: if rows of ours exist and not one reads as labelled, treat it as a failed read. A systemic empty
  answer would pass the per-collection check by agreeing with itself.

## 5. Owner and managed users

Plex cannot restrict the server owner, so skip rather than error. Managed users' restriction profiles (parental
controls) are never modified.

## 6. Throttle plex.tv adaptively

Owner decision: the old fixed 1 write/s floor was needlessly slow on a healthy server. The floor is
`plextv.throttle_s` (default 0, as fast as plex.tv accepts). On a 429 the pace jumps to at least 1s, doubles up to
30s, and eases back toward the floor on each clean write. Do not reinstate a hard 1/s floor. Runs must be
resume-safe: a crash mid-run never leaves a half-applied user.

## 7 to 11

No separate evidence. Scaffolding cleanup in `finally`, dry run on every write path, encrypted secrets, an
`events` row per write, and recorded fixtures for new PMS or plex.tv response shapes are stated in full in the
rules file.

## Removing items from a collection

Measured on a real server on 2026-12-08 (PMS with about 5,000 shows, 120,000 episodes and 51 smart collections
in the TV library), on a throwaway collection that was deleted afterwards. These are behaviours, so there is no
fixture; `PlexClient.set_items` and `_remove_items` rely on the first two.

- There is no bulk removal. `DELETE /library/collections/{id}/items/{a},{b},{c}` answers 404 in 10 ms and removes
  nothing, also when one of the ids is a member.
- Removals sent in parallel all land. Four `DELETE`s for one collection sent together took 2.8s in total (2.0s to
  2.8s each) against 1.7s each one after another, and all four items were gone on the next read. Wider than four
  is unmeasured.
- Removing an item that is already gone answers 200 with the collection's metadata, at the full cost of a
  removal (1.8s). It is not a 404.
- Where the time goes: a nightly run's Plex log showed 1.15s of each 1.7s TV removal spent re-evaluating the
  library's 51 smart collections, once per removal. An add of any number of items costs the same as one removal.

## Rows Plex sorts (smart id-list rows)

Measured on a real server on 2026-12-13 AEDT (2026-12-12 UTC, the fixture's date), on throwaway rows labelled with both values of group bit 0, never
promoted and deleted afterwards. The recorded shapes are in `tests/fixtures/pms_smart_id_list_row.json`. A row
with `sorted_by = "plex"` is a smart collection whose rule is a fixed id list
(`.../sections/{id}/all?type={1|2}&id=...&sort=...`), written by `PlexClient.create_smart_collection` and
`set_smart_items`.

- Labels and share filters hide a smart row exactly like a hand-picked one: 0 of 50 accounts saw it. So the
  write ordering in rule 1 holds unchanged, and a rebuilt row is created and labelled before the old one is
  deleted.
- Browse-hide works on it (`collectionMode` 0), and a poster set on it survives the in-place PUT that replaces the
  ids and sort.
- A smart row may take the title of a live or a deleted hand-picked row, so a switch can create the new row under
  the old name.
- `sort=audienceRating:desc` and `sort=originallyAvailableAt:desc` order the children. `sort=random` keeps one
  order between ordinary Home loads and reshuffles when Plex rebuilds the hub.
- Cost: Plex builds an id-list row in a few milliseconds where a hand-picked one costs 140 to 290 ms in a Movies
  library of about 10,000 titles.
- A hand-picked row cannot become a smart one in place, nor the reverse, so a switch rebuilds the row and gives it a
  new ratingKey once (the #119 trade-off, chosen by the owner).
- A smart row created with a blank or non-matching id list holds 0 titles (a blank `id=` does not mean the whole
  library), and a later PUT of real ids to it is refused with HTTP 400 (2026-12-13). So a row cannot be created
  empty, labelled and then filled: a switch has the same unlabelled window a first-row create has, and a Plex row
  is never written an empty id list, because it could not be refilled.

### Rows that hide watched titles

Measured on throwaway servers on 2026-12-26 and 2026-12-27. The shapes are in
`tests/fixtures/pms_smart_hide_watched_*.xml.txt`. The rule gains `&unwatched=1` for films and
`&show.unwatchedLeaves=1` for shows (`unwatched=1` on shows would drop a show after its first episode).

- Plex judges the condition by the server OWNER's history for everyone, until the collection's
  `collectionFilterBasedOnUser` is 1 (`PUT .../prefs`; plexapi `filterUserUpdate("user")`). A collection is created
  without it. Found on a live server on 2027-01-01: 47 accounts all read one list of 21 films with 308 watched ones
  among them, and after the PUT 47 different lists with none. The recordings below read one account only, which hid
  this. `PlexClient.hide_by_viewer` sets it, after the row is labelled, and on the next run for a row made before.
  Not recorded as a fixture: the live listing carried the attribute only on the row where it had been set.
- So the children read as the owner leave out what the owner watched. The members are the ids in the rule
  (`plex_pms.row_members`); the children never decide a diff, a rebuild or a delete.
- `childCount` stays the full number, and the collection stays in the library's collections listing when its viewer
  has watched all of it (0 children, still listed). So the check after a trim still sees such a row.

## A refresh after a watch

`engine/refresh.py` changes the members, order and name of a row that exists. It runs none of rule 1's steps,
because nothing it may do changes who can see a row.

- `clients/plex_guard.py` sits on the HTTP session and refuses every other write to the server before it is sent.
  A collection can be written only once a fresh read has shown the person label and all seven group labels.
- It waits for the run lock, and for a `privacy.sync` or `run.promote` job a cut-short run left behind.
- A row that would need a create, a rebuild, a label or a delete is left for the next run.

## Trailer clips

`services/trailers/` writes clips to disk, adds their folder to the owner's film and TV libraries, and edits the
items Plex makes of them. Those are the only items (rather than collections) Shortlist writes to. Measured on a
throwaway PMS 1.43.6; shapes in `tests/fixtures/pms_clip_*.xml.txt`, `pms_browse_*.xml.txt` and
`pms_sections_folders.xml.txt`.

- A hidden folder added as a library's own extra folder is scanned. A hidden folder is skipped when Plex scans the
  folder around it, so `.shortlist-clips` can sit beside or inside a library (2026-12-31).
- Editing a library replaces its whole folder list, so it is written only while Plex can open every folder that stays,
  read again just before (the owner can add one meanwhile), and a folder Plex then lacks is put back.
- `GET /library/sections/{key}/refresh?path=…` is ignored while the library holds no titles. A whole refresh works.
- A real file merges into the clip's item within about 1 s, and the clip's part goes 0.4 s after the file is deleted.
  `release_item` then unlocks title sort, `originallyAvailableAt`, `addedAt` and ratings and refreshes metadata,
  which restores them fully (2026-12-31).
- In a library of 15,000 titles, adding the folder took under 0.1 s and 50 clips were listed within 8 s.
- A file is deleted only when `trailer_files` records it, in the folder it was made in, while that folder still holds
  the marker file. Never through a link, never recursively, never a file over 5 MB.
- An item is edited only when it matched the title its clip was written for and holds no real file
  (`PlexClient.holds_real_title`).
- A clip is told apart by its item's rating key and files, never by the label alone, which it lacks until it has been
  held back (`PlexClient.clips`, `stand_in_keys`). A clip Plex matched since the last look is found by its folder.
- Agregarr's trailer of the same title joins our clip's item in the same library, films and shows alike. When our file
  goes the item stays with theirs, so it gets its fields back and keeps the label (2026-12-31).
- An item gets its fields back only while its sort title is the one `hold_back` wrote (`ClipItem.held_back`), so a title
  of the owner's that a stopped pass never edited keeps its own locks and dates. Both kinds tried on PMS 1.43.6
  (2026-12-31).
- Plex keeps a deleted file's title without **Empty trash automatically**, so the row can't be turned on without it.
- Overseerr marks a film in any library it scans as available, a clip's film included, and a request already waiting
  there is closed by the same scan. `trailers/overseerr.py` sets those films back to unknown (never one a library
  holds) before a send and at each Watchlist pass, and removes the clip of a title once it is asked for.
- Not measured: a real Plex Pass server, and a row of clips on someone's Home screen.
