# Slow smart collection check: implementation plan

> **For agentic workers:** implement task by task with tests first (`superpowers:test-driven-development`). Steps use
> checkbox syntax. Run only the test file each task names (`pytest tests/unit/test_x.py`, never bare `pytest`).

**Goal:** flag a smart collection whose only condition is "episode unwatched" in a show library over 20,000 episodes,
and tell the owner on the run page and in a notification what to change.

**Architecture:** a pure rule parser plus a read-only `PlexClient` method in the engine; a best-effort phase at the
end of `pipeline.run` stores the result on `RunReport`; `run_persistence` writes it into `runs.stats`; a notification
card and a run-page callout read it. No schema change (`stats` is free-form JSON).

**Spec:** `.claude/docs/plans/slow-smart-collection-check-design.md`

## Global constraints

- Read-only: nothing here writes to Plex (plex-safety rule 4: never touch a collection Shortlist did not create).
- Flag exactly one pattern: show library (`type=2`), conditions after dropping `type`, `sort`, `limit` are exactly
  `episode.unwatched=1`. Library must hold more than `20_000` episodes.
- A failure anywhere in the check logs a warning and leaves the result unmeasured (`None`); it never fails a run.
- User-facing text follows `.claude/rules/writing.md` (no em dashes, no internals, no measurements from our server;
  `python scripts/check_prose.py` must pass). "row" not "collection" for Shortlist's own rows; the flagged thing IS a
  Plex collection, so "smart collection" is correct for it.
- Fixture: `tests/fixtures/pms_smart_collection_rules.json` (recorded from a real PMS 1.43.6; read its `_why`).

## Review focus

- Content URI is percent-encoded (`sort=originallyAvailableAt%3Adesc`) and carries a `server://…` prefix: parse the
  query part, decode it, compare decoded keys/values.
- `episode.unwatched=1` combined with any other condition (fixture: "Unfinished Series", "Limited Series") must NOT be
  flagged; neither must a movie library rule or a non-smart collection (`content` absent/empty).
- A section whose episode count read fails, or a collection with no `content`, is skipped; the rest still checked.
- Run with no users (privacy sync, `run(ctx, [])`) must not run the check or touch the report field.
- Notification must clear when a newer run measured the key and found nothing, and must not re-appear after dismissal
  for the same collection on the next night.

---

### Task 1: Rule parser and PlexClient check

**Files:**
- Modify: `shortlist/engine/clients/plex_pms.py` (dataclass beside `LibraryCollection` ~line 105; method near
  `list_collections` ~line 939)
- Test: `tests/unit/test_smart_collection_check.py` (new)

**Interfaces (produces):**
- `@dataclass(frozen=True) class SlowSmartCollection: section_key: str; section_title: str; rating_key: str; title: str`
- `def is_unnarrowed_episode_unwatched(content: str) -> bool` (module-level, pure)
- `MIN_EPISODES_FOR_SLOW_RULE = 20_000`
- `PlexClient.slow_smart_collections(self) -> list[SlowSmartCollection]`: for each show section (`self.sections(("show",))`),
  read the episode count cheaply (plexapi `section.totalViewSize(libtype="episode", includeCollections=False)`; any
  exception → `logger.warning` and skip that section), skip sections at or under the threshold, then check each
  collection from `self._section_collections(section)` with `collection.smart` and a non-empty `collection.content`.

- [ ] **Step 1: failing tests.**
  - `test_the_recorded_slow_rule_is_flagged`: `is_unnarrowed_episode_unwatched(fixture["episode_unwatched_only_before_fix"]["content"]) is True`.
  - `test_no_rule_on_the_recorded_server_today_is_flagged`: every `content` in `fixture["sections"][*]["collections"]` → `False` (the server was fixed; includes "Unfinished Series" and "Limited Series", which combine `episode.unwatched=1` with another condition).
  - `test_sort_and_limit_are_not_conditions`: `"server://X/com.plexapp.plugins.library/library/sections/2/all?type=2&episode.unwatched=1"` → `True`; same with `&sort=random&limit=10` → `True`.
  - `test_a_movie_library_rule_is_not_flagged`: `type=1&episode.unwatched=1` → `False`.
  - `test_empty_or_odd_content_is_not_flagged`: `""`, `"server://X/no-query"` → `False`.
  - `test_slow_smart_collections_flags_a_big_show_library`: a `PlexClient` built the way existing tests build one with a fake server (find the helper in `tests/unit/test_clients_plex*.py`), one show section with `totalViewSize` → `121278` and two smart collections (the recorded slow rule, plus "Unfinished Series" from the fixture) and one non-smart collection → returns exactly one `SlowSmartCollection` with that title and ratingKey.
  - `test_a_library_at_the_threshold_is_not_checked`: `totalViewSize` → `20_000` → `[]`.
  - `test_an_unreadable_section_is_skipped`: two show sections, the first's `totalViewSize` raises; the second (big, slow rule) is still reported.
- [ ] **Step 2:** `pytest tests/unit/test_smart_collection_check.py` → FAIL (names undefined).
- [ ] **Step 3:** implement. Parse with `urllib.parse.urlsplit(content).query` → `parse_qsl(…, keep_blank_values=True)`; conditions = pairs whose key is not in `{"type", "sort", "limit"}`; flag iff `("type","2")` present and conditions == `[("episode.unwatched","1")]`.
- [ ] **Step 4:** same command → PASS.
- [ ] **Step 5:** commit `feat(engine): spot a smart collection that makes every Plex write slow`.

### Task 2: Run report, pipeline phase, persistence

**Files:**
- Modify: `shortlist/engine/models.py` (`RunReport`, ~line 1754): `slow_smart_collections: list[SlowSmartCollection] | None = None` — `None` means not measured. Import from the client module only if that doesn't create a cycle; otherwise move the dataclass to `models.py` and import it in `plex_pms.py` (update Task 1's import).
- Modify: `shortlist/engine/pipeline.py` `run()`: after `_collection_order_phase(ctx, order_work)`, when `users` is non-empty, call new `_slow_smart_collection_phase(ctx, report)`; it sets `report.slow_smart_collections = ctx.plex.slow_smart_collections()` (use whatever attribute `run()` already uses for the PMS client), catching `Exception` → `logger.warning("smart collection check skipped: {}", exc)`.
- Modify: `shortlist/server/services/run_persistence.py` (~line 1851, beside `unreadable_filters`): when not `None`, `stats["slow_smart_collections"] = [{"section_key", "section_title", "rating_key", "title"} …]`.
- Test: the existing pipeline test file that covers end-of-run phases (find where `_collection_order_phase` is exercised) and `tests/unit/test_run_persistence.py`.

- [ ] **Step 1: failing tests.**
  - pipeline: `test_a_run_records_slow_smart_collections` (fake client returns one → report carries it); `test_a_failing_check_leaves_the_run_ok` (client raises → `report.slow_smart_collections is None`, run status unchanged); `test_a_privacy_sync_does_not_check` (`run(ctx, [])` → client method not called).
  - persistence: `test_slow_smart_collections_are_stored_when_measured` (list of dicts with those four keys); `test_the_key_is_absent_when_not_measured`; `test_an_empty_measurement_is_stored_as_an_empty_list`.
- [ ] **Step 2:** run those two files → FAIL.
- [ ] **Step 3:** implement as above.
- [ ] **Step 4:** run → PASS.
- [ ] **Step 5:** commit `feat(runs): record smart collections that slow Plex writes`.

### Task 3: Notification card

**Files:**
- Modify: `shortlist/server/notifications.py`: new `_slow_smart_collections(session: Session) -> dict | None` using `_newest_run_with(session, "slow_smart_collections")`; add it to the list in `build_notifications` beside `_shelf_contention`.
- Test: `tests/unit/test_notifications.py`

Card (exact copy; one entry per flagged collection in the bullet list):
- `id`: `"slow-smart-collection-" + "-".join(sorted(rating_keys))` (stable night to night, so a dismissal holds; a different collection re-surfaces)
- `severity`: `"warning"`, `dismissable`: `True`, `action_url`: `/runs/{run.id}`, `action_label`: `"See the run"`
- `title`: `"A smart collection is slowing your runs"`
- `body`:
  ```
  Each time Shortlist changes a row, Plex re-checks every smart collection in that library. These smart collections make that check scan every episode, which adds several seconds to each change and can stretch a run past an hour:

  • {title} ({section_title})

  In Plex, edit each one and change its rule "Episode unwatched" to "Unwatched". It keeps the same shows. If Kometa made it, change `episode_unplayed: true` to `unplayed_episodes: true` in your Kometa config instead, or Kometa will put the old rule back.
  ```

- [ ] **Step 1: failing tests:** `test_no_card_without_a_measurement`; `test_no_card_when_the_newest_measurement_is_empty` (older run flagged, newer run `[]`); `test_card_names_each_slow_collection` (title, library, the exact "Episode unwatched" / "Unwatched" / `unplayed_episodes` strings); `test_card_id_is_stable_across_runs` (two runs flagging the same ratingKey → same id).
- [ ] **Step 2:** `pytest tests/unit/test_notifications.py -k slow_smart` → FAIL.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** → PASS; `python scripts/check_prose.py` passes.
- [ ] **Step 5:** commit `feat(notifications): say which smart collection slows every run`.

### Task 4: Run page callout

**Files:**
- Modify: `web/src/lib/types.ts` `RunStats` (~line 658): `slow_smart_collections?: { section_key: string; section_title: string; rating_key: string; title: string }[];`
- Create: `web/src/components/runs/run-slow-plex-callout.tsx`; render it in `web/src/pages/run-detail.tsx` next to the existing privacy callout, using the same callout component/styling that file already uses.
- Test: `web/src/components/runs/run-slow-plex-callout.test.tsx`

Callout copy: heading `Smart collections slowing this run`; one line per entry: `"{title}" in {section_title}`; then `Change its rule "Episode unwatched" to "Unwatched" in Plex (or "episode_unplayed" to "unplayed_episodes" in Kometa).` and a link `Why this slows runs` to the docs anchor from Task 5 (use the docs-link helper other callouts use).

- [ ] **Step 1: failing tests:** renders nothing when the key is absent or empty; renders each title and library; shows the rule change text and the docs link.
- [ ] **Step 2:** `pnpm -C web exec vitest run src/components/runs/run-slow-plex-callout.test.tsx` → FAIL.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** → PASS; `pnpm -C web exec tsc -b` clean; `pnpm -C web lint` clean.
- [ ] **Step 5:** commit `feat(web): show smart collections that slow a run`.

### Task 5: Docs and changelog

**Files:**
- Modify: `docs/guides/troubleshooting.md`: new `### Runs are slow on a big TV library` after "Shortlist can't reach Plex". Task first: what to change (Plex Web rule "Episode unwatched" → "Unwatched"; Kometa `episode_unplayed` → `unplayed_episodes`), then one short paragraph on why (Plex re-checks every smart collection after each change; a rule that checks every episode makes each check slow on a large library). No measurements, no internals.
- Modify: `CHANGELOG.md` Unreleased: one line, e.g. `- Runs now name a smart collection in Plex that slows every row change, and say how to fix it.`
- Regenerate: `python scripts/build_llms_full.py`.

- [ ] **Step 1:** write; `python scripts/check_prose.py` passes; `pytest tests/unit/test_llms_full.py` passes.
- [ ] **Step 2:** commit `docs: troubleshoot slow runs caused by a smart collection`.

## Finish

`ruff check . && ruff format --check .`; push a branch; `gh workflow run ci.yml --ref <branch>`; push `dev` once green.
No Architecture Review trigger: read-only against Plex, no privacy, migration, auth or identity change.
