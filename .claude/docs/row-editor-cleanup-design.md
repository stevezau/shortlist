# Row editor cleanup

Status: shipped. Covers the row editor's kind picker, per-kind settings, kind switching and the summary.
`web/src/lib/row-kinds.ts` and `web/src/lib/row-kind-meta.ts` implement it and cite §3–§5 and §11.
Mockup (private canvas, interactive): https://claude.ai/artifact/69KJGefNd3hmhJ2Ekf1JAT

## 1. Why

Rows have a kind, and the editor shows only that kind's settings. Every setting explains itself to someone
who has never used Shortlist, and the "What this row will do" summary is complete. Before this, Seasons
showed on non-seasonal rows, "watch it again" showed on every row, request settings used checkboxes, and the
rotation setting only rendered when the watch count was 1 or 2.

## 2. The rule this design keeps

Nothing that works is removed, and opening a row never changes its behaviour. Every field keeps its value;
the editor changes only what it shows and how it is worded. Every combination the engine supports stays
reachable (seasonal + shared, seasonal + rewatch, seasonal + a `{top_seed}` name, a `{top_seed}` row
blending several watches, rewatch fill-up settings).

No backend, engine or schema change, no migration. The kind is worked out from fields the row already has.

## 3. Row kinds

A "What kind of row is this?" group sits under "How it looks on Plex". It is a radio list. Titles and
descriptions live in `KIND_META` (`row-kind-meta.ts`); that file is the source for the wording. The kinds:

- **Picked for You**: titles they haven't seen, matched to everything they like.
- **Because you watched**: more like one recent watch, named after it ("Because you watched Dune").
- **Watch it again**: favourites they've finished.
- **Your requests**: titles they requested that are now on Plex (`requests_row`; added after this design,
  per person only, never shared, rewatch or seasonal).
- **Seasonal**: appears only around the seasons you pick. Filled any of the other ways except Your requests
  (`SEASONAL_FILLS`).
- **Popular on this server**: what many people watch. One shared row.

**Seasonal has a fill.** Its block asks "Which seasons" (season checkboxes and the two day fields), then
"How it's filled". The chosen fill's settings show as they would for that kind. This keeps every seasonal
combination reachable.

### 3.1 Working out the kind (no stored column)

`rowKindOf` reads the editor's current draft, in this order:

1. `seasons` non-empty: **Seasonal**; its fill is steps 2–6 applied to the rest of the row.
2. `requests_row`: **Your requests**.
3. `build == "shared"`: **Popular on this server**.
4. `rewatch`: **Watch it again**.
5. The row names a seed (`{top_seed}` in its effective name), or its effective `max_seeds` is 1 or 2:
   **Because you watched**.
6. Otherwise **Picked for You**.

"Effective" means the inherited global when the row inherits. For the default row (`slug == "picked"`) the
effective name is the global `row.name_template`, not the row's own empty column.

Step 5 checks the name before the watch count on purpose: a `{top_seed}` row blending 3 watches is a
"Because you watched" row to its owner, and the name is what viewers see.

### 3.2 The default row

Same picker. Seasonal is disabled with "The default row can't be seasonal" (the server refuses seasons on
it). Every other kind stays available, except when its effective name (the global `row.name_template`)
contains `{top_seed}`: then Picked for You and Popular on this server are disabled with "This row's name
(set in Settings) follows one watch. Change it in Settings first." and a link to Settings › Row defaults
(`/settings#defaults`), since the editor can't rename it. Picked for You would read straight back as
Because you watched, and a shared row has no watch to fill it with. Watch it again stays available: the
engine names it after a watch too (§15.12). The default row's name and size come from Settings.
`kindDisabledReason` in `row-kinds.ts` implements this.

## 4. Switching kind

Picking a different kind (or a different Seasonal fill) applies a patch (`applyRowKind`) to the draft:

- **→ Picked for You:** `build=per_person`, `rewatch=false`, `seed_window=1`, `max_seeds=null` (inherit).
  If the global `max_seeds` is 1 or 2, set `max_seeds=3` instead, or step 5 would read the row back as
  Because you watched.
- **→ Because you watched:** `build=per_person`, `rewatch=false`, `max_seeds=namedRowSeeds(media)` (1 for a
  single-media row, 2 for both), `seed_window` unchanged. Already Because you watched (e.g. switching only
  the Seasonal fill): nothing changes.
- **→ Watch it again:** `build=per_person`, `rewatch=true`, `unstarted_only=false` (the API rejects the
  pair), `seed_window=1`. `watched_pct` is not raised: the slider is hidden on this kind and the engine
  ignores the cap on a rewatch row, so raising it would only lose the value the row goes back to.
- **→ Popular on this server:** `build=shared`, `request_tag` cleared.
- **→ Seasonal:** `seasons` = every season in the catalogue (what "Follow the calendar" wrote before), or
  the baseline's seasons if it was loaded seasonal; lead/after days unchanged; the fill is the kind on
  screen (§15.3).
- **Leaving Seasonal:** `seasons=[]`.

The fields these patches can write are `KIND_FIELDS` (`row-kinds.ts`); a test holds the list to exactly what
`applyRowKind` writes.

**Switches are relative to a baseline, never to the previous switch.** The editor keeps `kindBaseline`: the
`KIND_FIELDS` and name as loaded (saved row) or as prefilled (new row / template). Every switch is
`applyRowKind(kindSwitchBase(draft, kindBaseline, target), target)`, which is `{...draft, ...kindBaseline}`
except that entering Seasonal keeps the row on screen and staying seasonal keeps the seasons on screen
(§15.3). Switching back to the loaded kind restores the loaded values exactly. A hand edit writes through to
the baseline only when the baseline's own kind shows that setting (§15.2); a switch never does. So a new
row's typed name, and an edit made in the loaded kind, survive switches, while an edit made only in a
switched-to kind goes back with it.

Fields the new kind hides but the engine ignores are left untouched, so switching back restores them.
Fields the new kind hides and the engine still reads are reset by the patches above. Today that is only
`seed_window` (the engine rotates the lead seed only when `seed_window > 1`: `history.py:derive_seeds`, `_cycle_window`).

If a loaded row already holds such a value (e.g. a Picked for You row with `seed_window > 1`), the editor
shows that setting anyway, with a note and a Reset button, until it is back at its default (`hiddenButRead`).
A hidden setting must never quietly change what a row does.

### 4.1 Confirm dialog

On a saved row, picking a kind opens a dialog first: "Change this row to X?", then "This will:" with one
plain sentence per consequence, generated from the patch by `describeKindChange` (fields changed, settings
that appear or disappear, forced behaviour). "Picks new titles every night, so it keeps up with their latest
watch." is added whenever the resulting row follows a watch (`followsAWatch` on the result, under the name it
ends up with, so turning the optional `{top_seed}` rename on adds it). Buttons: Cancel / Change it; closing
either way returns focus to the kind radio. On a new, unsaved row the switch applies with no dialog.

The footer says what saving does on Plex, compared with the row as saved (not with an unsaved earlier
switch). From `row_changes.plan_row_changes`, the `rows.visibility` job and `pipeline.promote_user_rows` /
`_promote_one`:

- The build changes (to or from Popular on this server): the §11 sentence, and only that one.
  `plan_row_changes` returns straight after planning the build flip, so no visibility pass runs at that
  save even when the same switch also changes the seasons.
- Entering Seasonal: "Saving applies the season dates on Plex straight away. If today is outside them, the
  row is hidden now." The seasons change queues `rows.visibility` with the row's slug, drained before the
  PATCH returns. It merges every account's excludes, then promotes each collection it can identify
  (delivery ledger, or a static title). `_promote_one` demotes a dormant spec's collection off every
  surface.
- Leaving Seasonal: "If it's hidden between seasons right now, saving puts it back on Plex straight away,
  still holding the titles from its last season." The same pass runs; the spec is no longer dormant, so the
  collections kept (unbuilt) between seasons are promoted per the row's placement. Nothing is rebuilt at save.
- Every other switch: "Nothing changes on Plex until you save and the row next runs."

A switch to per-person can be refused at save (HTTP 422) when another per-person row already uses the same
name in a shared library (`api/collections.py`); the editor shows that error as usual.

### 4.2 Names

A row whose name contains `{top_seed}`, switched to a fill other than Because you watched, would read
straight back as Because you watched (§3.1 step 5). So the dialog asks for a new name, prefilled with that
kind's template name (e.g. "✨ {library_name} Picks"). A row whose name uses `{season}` or `{season_emoji}`
that stops being seasonal needs one too, because the API refuses such a name on a row with no seasons
(`reject_season_name_without_seasons`). It is prefilled the same way, whether or not the fill changes. A name
with both drops whichever the target can't fill (to Because you watched it keeps `{top_seed}`). The new name
is refused while it still carries a placeholder that made the old one impossible. Switching to Because you
watched with no `{top_seed}` in the name offers an optional rename to "🎯 Because you watched {top_seed}". On
a new row the proposed name goes straight into the Name box, and switching back gives back what was typed.

**Saving a switch that renames the row** (saved, non-default rows; owner decision). Each confirmed switch
sets the pending rename to exactly its own rename, or clears it, so a later switch back never carries an
earlier one's name. A name merely typed in the Name box is never sent by Save; only a rename confirmed in the
kind dialog is.

- **The build stays, the row is on, and neither name has `{top_seed}`.** Save sends the settings and the new
  name (`name`, `name_template`) in ONE PATCH with `defer_rename: true`, then opens the rename screen with
  state `{ proposedName, oldTemplate, alreadySaved: true }` (`oldTemplate` is the saved row's
  `name_template || name` before this save). One PATCH because the switch can be refused under the old name:
  the API rejects `{season}` on a row with no seasons, so saving the settings first and renaming after could
  never succeed for a row leaving Seasonal. With `alreadySaved`, the rename screen skips its own PATCH and
  streams the rename from `oldTemplate` (the title the collections on Plex still carry), auto-starting once
  (`row-rename-dialog.tsx` starts on arrival; there is no "abandon" step). The Rename… button and a direct
  URL keep the old path (PATCH with `defer_rename`, then stream).
- **The build flips** (per-person ↔ shared). Save sends the new name WITHOUT `defer_rename` and does not open
  the rename screen: `plan_row_changes` deletes the old build's collections at save, so there is nothing on
  Plex to rename and the row is rebuilt under the new name. The dialog says "The new name is used when the
  row is rebuilt.", and the note under the Name box says the same.
- **Either name has `{top_seed}`, or the row is switched off:** the same PATCH with `defer_rename: true`, and
  no rename screen (it can't render a `{top_seed}` title; an off row has nothing on Plex). "The new name
  appears on Plex the next time the row runs." / "…when you turn it back on and it runs." (§15.1)
- **A failed save** (e.g. 422) navigates nowhere and keeps the rename pending in the Name box, which edits it
  (§15.4), so it can be fixed and saved again.

For the default row the name lives in Settings, so the dialog links there instead of offering a rename.

## 5. What each kind shows

Unchanged groups on every kind: How it looks on Plex, Who gets it, the Libraries / Row size / Pick order part
of What goes in it, When it updates → Cadence, Where and when people see it, Remove this row. The code that
decides visibility is the kind→settings map in `row-kinds.ts` / `row-kind-settings.tsx`.

**Picked for You**: kind block "How picks are chosen": How many recent watches to match (`max_seeds`; its
"Use the global default" switch is disabled, with the reason, when the global is 1 or 2, since following it
would make the row Because you watched), When someone hasn't watched enough (`cold_start`). What goes in it
adds Sources (+ Recent watches for AI web search when that source is on), Already-watched titles, Only series
they haven't started (not on a movies-only row), Recent releases. When it updates adds How often it changes,
Hold when they aren't watching. Requests.

**Because you watched**: kind block "Which watch it's based on":
- **Based on** (radio, replaces the `max_seeds` number on this kind). Films and shows: "Their latest film
  and their latest show" (2) / "Only the very last thing they watched" (1) / "A blend of their last [N]
  watches" (N ≥ 3, number field). Single-media rows: "Their latest film" (or show) (1) / "A blend of their
  last [N] films" (N ≥ 2). On a row whose name has `{top_seed}`, the blend option carries a **Use the global
  default (N)** switch (writes `max_seeds=null`; the number box shows the global and is disabled while it's
  on). Only there: without `{top_seed}`, inheriting a global of 3 or more reads as Picked for You.
- **Take turns between their last [N] watches** (`seed_window`, 1–20). Always rendered. Enabled when
  `max_seeds ≤ 2`; otherwise disabled with "Doesn't work with a blend of 3 or more. Choose one of the other
  Based on options to use it." and, when disabled, it shows only that reason.
- When someone hasn't watched enough, and directly under it **Name for someone who's new** (`fallback_name`;
  it is only used in that case).
- A fact line: "Picks new titles every night, so it keeps up with their latest watch." Only while the row
  follows a watch (a `{top_seed}` name, or taking turns); otherwise How often it changes applies.
- What goes in it and When it updates as Picked for You, minus How often it changes (forced nightly, shown
  as the fact line) and minus Hold when rotation is above 1 (the engine forces it off: `rows.py:effective_idle_hold_days`).

**Watch it again**: kind block "Which titles come back": Skip titles finished in the last [N] days
(`rewatch_cooldown_days`), When someone hasn't watched enough, and "If they run out of finished titles, the
rest of the row is filled with new picks. How those are found is under What goes in it." What goes in it
shows a "When their finished titles run out" sub-heading with How many recent watches to match, Sources,
Recent releases (the engine reads all of these for the fill-up). Hidden: Already-watched titles (the engine
overrides it on a rewatch row: `rows.py:excludes_watched`) and Only series they haven't started (the API rejects the pair, §15.8). When
it updates: How often it changes, Hold. Requests (the fill-up can request).

**Popular on this server**: kind block "What counts as popular": Only titles watched by at least [N] people
(`min_watchers`), plus the reach warning. Hidden: Sources, Already-watched, Recent releases, cold start, How
often it changes, Hold, Requests (replaced by "A shared row never asks for missing titles"). The Recommended
"Just me" cell stays disabled.

**Seasonal**: its block (seasons + fill) followed by the fill kind's settings above. The "add {season} to the
name" and "doesn't run nightly" hints live in the block.

## 6. Wording and layout changes

- "Watches every source builds from" → **How many recent watches to match**, with "More gives a broader mix
  of everything they like; fewer stays close to what they've watched lately." The old label assumed the
  reader knew what a source and a seed are.
- "Recent watches to choose from" → **Take turns between their last [N] watches**. The owner could not find
  or decode the old one. Disabled, it shows only why.
- The amber "Set it to 2" warning under Based on → neutral help under a selected blend on a `{top_seed}` row:
  "Picks mix all of these watches, but the name only mentions the latest one, and it can't take turns while
  blending." (the last clause only for a blend above 2, when rotation is off). One engine-truthful caveat
  stays as neutral text with no instruction, on "Only the very last thing they watched" for a films-and-shows
  row: "A watch is either a film or a show, never both, so one of your two libraries would get nothing to
  build from."
- Label-plus-sentence duplicates collapse into one sentence with the number inline.
- When someone hasn't watched enough: "Someone counts as new until they've watched 10 titles. The 10 applies
  to every row: change it in Settings." (10 is the live `min_history`; it is per-person in the engine, so it
  cannot be per-row.)
- "Where people see it" → **Where and when people see it** (it holds Show this row (days)).
- Rated by stays under Highest rated, with "Shared by every row and by requests: changing it here changes it
  everywhere." It writes the global setting.
- Pick order: unchanged. No tooltips.
- Removed as controls, replaced by the kind picker: Per person / Shared, "Make this a 'watch it again' row",
  the Seasons group's "Follow the calendar" switch. Their fields are still written by the kind patches.

Every other control keeps its UX: Use the global default switch with "Currently X. Change the global
default", Cadence with Run at, the How often / Hold presets, the placement grid and explainer, per-library
shelf position, Show this row, Sort prefix, Poster modes, Libraries chips, Everyone / Choose people, Sources,
Rename…, the header (On switch, Run now, Runs, Remove or delete), the effectiveness tiles, Remove from Plex /
Delete, the sticky Save bar.

## 7. Requests

- Every "use the default" toggle and both on/off settings are the shared `InheritableField` + `Switch`.
  Rule going forward: a switch for one on/off setting; checkboxes only for picking items from a list.
- Hidden when they cannot take effect. On the Overseerr/Seerr route the request carries no tags and no root
  folder or profile (`clients/seerr.py` module docstring, `requests.py:_request_one_seerr`). The "not set up" and
  "no library" conditions are decided in the editor (`web/src/components/rows/row-request-settings.tsx`):
  - Radarr root folder and quality profile: when `requests.target` is Overseerr/Seerr, Radarr isn't set up,
    or the row has no movie library.
  - Sonarr root folder, quality profile and "How much of a show": same for Sonarr, or no show library.
  - Request tag and Tag with who it's for: when the target is Overseerr/Seerr.
  - Requests turned off: only the "requests are off" note, with a link to Settings.
  "Set up" means URL present and key saved (the Settings requests page).
- How many people must want it is counted per row. When exactly one person gets the row and the value is
  above 1, a warning: "Only one person gets this row, so any value above 1 means it never asks for anything."
- Order, most-used first: How many this row may ask for, Send automatically, Minimum rating, How many people
  must want it, Release years, Language, Tags, Radarr, Sonarr.
- The group is collapsed by default; its closed summary line states what the row will ask for.
- Radarr/Sonarr folder and profile are typed values (no dropdowns).
- Four request fields have no per-row control and follow Settings: `req_min_votes`, `req_auto_min_demand`,
  `req_auto_min_rating`, `req_min_rating_other`.

## 8. "What this row will do"

Every setting the editor shows for the row's kind has a line, and nothing hidden does, driven by the same
kind→settings map the editor uses. Lines: What it is (kind, and fill for Seasonal), Based on / Takes turns,
Someone new (with the fallback name), Skips and When they run out (Watch it again), Counts (Popular), Recent
releases, Sources in full, Rated by with Highest rated, Rebuilds (cadence), Changes (with the reason when
forced), Not watching (hold), Shelf position per library, Days, Requests in one line, and Status when the row
is off. No Poster line: the Plex card beside the name shows the poster. Inherited values say "(global
default)". A structural test over the kind map holds the rule.

- Status says switching a row off takes it off Plex straight away and nothing is built until it's back on
  (saving `enabled: false` plans RECONCILE `collection.disable`; the header toggle's confirm says the same).
- Someone new says the person gets no row when the fallback name itself uses `{top_seed}`, `{season}` or
  `{season_emoji}`, because `delivery.render_row_name` drops such a fallback.
- The default row's size line reads the global `row.size`, not the row's own empty `size`.

## 9. New-row gallery

Templates are grouped under the kinds, each group with the kind's description. Picked for You holds Picked
for You, Fresh finds, From the vault, Movie night and More TV to watch, each with a short note of how it
differs (e.g. "movies only, 10 titles, weekly"). The "Happy to see again" template is titled **Watch it
again**; its preset id `seen-it-already` stays and nothing keys off the title. Templates are starting points:
every field stays editable, including the kind.

## 10. Structure

- `web/src/lib/row-kinds.ts` (pure): `rowKindOf`, `applyRowKind`, `kindSwitchBase`, `normalizeKindResult`,
  `kindDisabledReason`, `renameProblem`, `describeKindChange`, `followsAWatch`. `row-kind-meta.ts` holds the
  kind titles and descriptions. Everything that decides visibility, the dialog text or the summary reads
  these.
- `web/src/components/rows/`: `row-kind-picker.tsx`, `row-kind-change-dialog.tsx`, `row-kind-settings.tsx`,
  `row-based-on-field.tsx`, `row-take-turns-setting.tsx`, `row-max-seeds-setting.tsx`, extracted from
  `row-editor.tsx` rather than grown inside it.
- `row-request-settings.tsx` takes the request target, Radarr/Sonarr readiness, the row's media and audience
  size as props.

## 11. Per-person ↔ shared on Plex

A `build` switch is allowed on any row, including the default row, and the editor offers it as the kind
picker. This design adds no new Plex behaviour.

- **Per person → shared.** At save, every person's copy is deleted (RECONCILE on the old build, then a
  share-filter pass: `row_changes.py`, `collection_reconcile.py`; the save waits for it). The next unscoped
  run builds one collection labelled `shortlist__shared_<slug>` (`engine/models.py`), delivered unpromoted
  and promoted after the merge (`pipeline.py`). If too few people have watched titles in common, nothing is
  built.
- **Shared → per person.** At save, the shared collection is deleted by its label (`collection_reconcile.py`)
  and its excludes are dropped after a complete read (`privacy.py`). The next run gives each person a private
  copy, with the first-row early exclude (`pipeline.py`, `_exclude_first_rows`).
- Covered by `test_api_row_changes.py::TestBuildFlip` and three integration tests in
  `test_api_collections.py`; nothing runs a flip through to the next run.

Dialog sentences:

- Per person → shared: "Saving removes everyone's own copy of this row from Plex right away. One shared
  row, the same for everyone who gets it, is built the next time the row runs, if enough people have watched
  titles in common. Until then, nobody has this row."
- Shared → per person: "Saving removes the shared row from Plex right away. Each person gets their own
  private row the next time the row runs. Until then, nobody has this row."

Not claimed, because the trace found exceptions: that a subset shared row is never visible outside its
audience (a brand-new subset shared row sits in outsiders' Collections tab until the end-of-run merge; the
early first-row exclude covers per-person rows only), or that every old copy is always cleaned up (a copy
the removal misses stays under its owner's label, private, until removed by hand). Both are pre-existing and
independent of this design; they are in the review backlog.

## 12. Testing

- `row-kinds.test.ts`: derivation for every kind × media × default row × inherited vs explicit `max_seeds`.
  `applyRowKind` round-trips for every from → to pair (`rowKindOf(applyRowKind(x, k)) == k`). Hidden-and-read
  fields are reset. The global `max_seeds ≤ 2` edge.
- `row-editor-kinds.test.tsx`: each kind shows exactly its settings; the dialog appears on saved rows and not
  new ones and lists the patch; a `{top_seed}` rename routes to the rename screen after save; Seasonal is
  disabled on the default row; a non-default hidden-and-read value shows with Reset.
- `row-request-settings.test.tsx`: the matrix target × Radarr set up × Sonarr set up × media, requests off,
  the one-person warning.
- `row-templates.test.tsx`: gallery grouping and the renamed title.
- e2e: `tests/e2e/test_collections_e2e.py` drives the editor.

## 13. Docs

User docs for this live in `docs/guides/rows.md` (row kinds, Seasonal fills, switching, Based on and Take
turns, per-row Requests rules); `docs/llms-full.txt` is rebuilt from it.

## 14. Out of scope

Engine, API and schema. Per-row `min_history`. Dropdowns for Radarr/Sonarr profiles. Controls for the four
request fields that have none. Row ordering on the Rows page.

## 15. Rules added in review

Each changes something the sections above describe.

1. **`{top_seed}` renames skip the rename screen.** The reconcile renders a `{top_seed}` title as "" without
   picks (`collection_reconcile._renamed_titles`), so it would report "renamed 0" and Plex would keep the old
   title. Where a kind switch's new name reaches Plex is `renameAt`: the row is off → "…when you turn it back
   on and it runs."; the build flips → "…used when the row is rebuilt."; either name has `{top_seed}` →
   saved with `defer_rename: true`, no navigation, "The new name appears on Plex the next time the row
   runs."; otherwise the rename screen (`alreadySaved`, §4.2). The dialog and the Name-box note share the
   wording.
2. **The baseline takes a hand edit only through a setting the baseline's own kind shows** (same setting
   key: Based on is not Picked for You's watch count). Picked for You → Because you watched → Take turns 5 →
   back: `seed_window` returns to the loaded 1. The dialog's lines describe what the switch does to the row
   ON SCREEN (draft → result), so that case lists "Stops taking turns between their last 5 watches." and
   never "Change nothing else" while something changes. Restorations have their own lines ("Turns Only
   series they haven't started back on.", "Sets the request tag back to …").
3. **Entering Seasonal keeps the kind on screen** (the fill is the row on screen, not the baseline's): the row
   on screen plus the baseline's seasons if it was seasonal, else every season. Staying seasonal keeps the
   seasons on screen. Everything else starts from the baseline (`kindSwitchBase`).
4. **The Name box shows a pending kind-switch rename** and edits it, with the dialog's checks
   (`renameProblem`: empty, or a placeholder that made the old name impossible). Save and Rename… are
   disabled meanwhile, so a refused save is fixed in place. With no switch pending, a typed name is never
   sent by Save.
5. **A switched-off row's Plex note:** "This row is switched off, so it isn't on Plex. These settings apply
   when you turn it back on." It includes a build flip: an off row has no collections and the visibility
   pass is planned only when `enabled_after`, but a build flip still queues a share-filter pass. With
   `paused_all` on (served in `GET /settings`), every note that waits on a run or a Plex pass ends "(Runs are
   paused in Settings, so this waits until they're resumed.)".
6. **A rename stream that fails after `alreadySaved`** says "Your settings and the new name were saved, but
   the rename didn't finish on Plex. It's applied the next time the row runs." above the error.
7. **Watch it again shows Take turns under "When their finished titles run out"** while the fill-up's
   effective `max_seeds` is 1 or 2, because the engine rotates that seed list too. Above 2 a leftover
   rotation is shown with Reset (`hiddenButRead`).
8. **Every switch's result obeys the API's pairing rules** (`validate_pairing` in
   `server/services/row_editing.py`): `normalizeKindResult` turns `unstarted_only` off when the result has
   `rewatch` or `media == "movie"`, after `kindSwitchBase` + `applyRowKind`, in the editor and in
   `describeKindChange` alike, so the dialog never says "Turns Only series they haven't started back on." for
   a value that can't be kept. The case: a Picked for You row over shows with the flag on → Watch it again or
   Popular → libraries narrowed to movies (the kind on screen doesn't show the flag, so the baseline keeps
   it) → back.
9. **A hand edit is taken into the baseline whole or not at all.** "Only series they haven't started" does
   not write `rewatch: false`: it is shown only where `rewatch` is already false, and `rewatch` is
   controlled by the always-visible kind setting. Otherwise `baselineTakes` let that write turn a loaded
   Watch it again baseline into Because you watched. Side effects the row needs stay, but go with the setting
   that made them: a blend chosen under Based on still stops taking turns, and that reset belongs to Because
   you watched, not to a Watch it again baseline the owner switched from. The library picker's
   `unstarted_only: false` on a movies-only row stays (the API needs it; `unstarted_only` doesn't decide the
   kind).
10. **A pending rename never changes the kind on screen.** The kind (and every setting read from it) comes
    from the draft under the name the switch was confirmed with; the Name box edits the rename, which
    `renameProblem` checks and Save refuses while it's wrong. Typing `{top_seed}` back into a rename away
    from Because you watched leaves Picked for You selected, and picking Because you watched from there
    switches back and drops the rename. The Plex card still shows the name as typed.
11. **The header's on/off switch is part of the saved row.** It saves at once; when that save succeeds the
    editor updates the form's `enabled` and its saved snapshot, so the row isn't flagged unsaved and Save
    sends the current value instead of undoing the switch. The dialog's Plex note, `renameAt` and the
    preview's Status all read that snapshot.
12. **A new name can't change whether the row follows a watch.** `{top_seed}` is in `mustNotUse` only on the
    way to Picked for You (it would read back as Because you watched) and Popular on this server (a shared
    row's picks carry no seed, `rows._shared_row`, so `delivery.render_row_name` renders no name and the row
    isn't built; the API accepts it regardless). The dialog and the Name box refuse it there: "A name with
    {top_seed} names the watch a row follows, and this kind doesn't follow one." Watch it again keeps it: the
    engine names that row after a watch too (`rows._names_a_seed` ignores rewatch) and rebuilds it nightly,
    so a `{top_seed}` row switched to it keeps its name, and one leaving Seasonal is offered the template
    name (season placeholders dropped) but may type one that keeps `{top_seed}`; the dialog's lines follow
    the name chosen (nightly or not). The dialog's reason for a required rename reads `because` (what made
    the old name impossible), not `mustNotUse`. On the way to Because you watched or Watch it again, the Name
    box keeps the confirmed name's `{top_seed}` status either way (`renameProblem`'s `confirmed`): the editor
    reads the row's settings from the confirmed name, so `followsAWatch` never changes silently. So whatever
    Save sends reads back (`rowKindOf`) as the kind on screen. The picker applies the same rule to the
    default row, whose name lives in Settings (§3.2).
13. **The header's switch and page Save never overlap.** Each PATCHes the whole row, so while the switch's
    save is in flight page Save and Rename… are disabled, and while a page Save is in flight the switch and
    its Try again are. Every switch PATCH, a retry included, is built from the row as it is when sent with
    only `enabled` changed, never the failed request replayed.
