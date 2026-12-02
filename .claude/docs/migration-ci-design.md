# Migration freeze: an applied migration's content never changes

Status: shipped. Covers: `scripts/check_migration_freeze.py`, `shortlist/server/db/alembic/frozen_migrations.txt`,
`tests/unit/test_migration_freeze.py`, the `lint` step in `.github/workflows/ci.yml` and the `migration-freeze`
pre-commit hook.

A migration that has run on a database is never replayed there. Editing the file changes what fresh installs get
and nothing else: every database already stamped at that revision keeps the old behaviour. The freeze makes such
an edit loud. It does not make it impossible.

---

## 1. Two different bugs share one symptom

"The migration did nothing on the database that mattered" has two causes. The freeze catches only the second.

- **No-op when first written (`0032`).** It compared a setting read from the DB to a bare string, but
  `SettingsStore.set` wraps every value in a `{"v": <value>}` envelope, so the comparison never matched. Fixed
  forward by `0034`. A fresh-database test could not see it either: it needed a seeded row in the shape the
  product writes.
- **Edited after it had run (`0082`).** The column was added to the file after an earlier version had already run
  against a development database, before the file was ever committed. A check against the file's first commit
  sees nothing. Fixed forward by `0083`, an idempotent, inspection-guarded `add_column`. That is the pattern to
  copy.

The freeze therefore must not be described as preventing the `0032` shape. The complementary rule for that shape
is in §6.

---

## 2. How often it happens

`git log --follow -- shortlist/server/db/alembic/versions/<file>` shows ten content-changing edits to
already-committed migrations between 2026-07-22 and 2026-09-14, so within about two months of the repo's first
commit (2026-07-12). Six were correct: a paired edit to `0001` that keeps the fresh-install schema in step with a
numbered migration for stamped installs (`0042`, `0065`), the `0032` neutering (`0034`, same commit), a
`downgrade()`-only narrowing (`0063`), a column-add removal paired with `0089` (`0088`) and a second,
downgrade-only `0088` edit. Four were real bugs with no paired migration:

- `0070` twice. The second edit removed its backfill entirely, 49 minutes after the first commit. Any database
  already stamped `0070` kept names the commit message called harmful.
- `0078`, `sa.DateTime` to `sa.DateTime(timezone=True)`, edited the day it was added. Benign, since SQLite
  ignores the flag.
- `0081`, a muted-collection skip and an int-parse guard. The skip avoids minting a credit against a row a
  person had muted. The guard avoids a crash-loop on a non-numeric id in historical JSON. Neither can run on a
  database already stamped `0081`.

Expect a legitimate fire roughly whenever a column is added to a table `0001` creates.

---

## 3. What the check compares

The manifest `shortlist/server/db/alembic/frozen_migrations.txt` holds one line per revision:
`<revision>  <fingerprint>  frozen | amended:<date>  [reason]`. It sits outside `versions/`, so Alembic never
scans it.

Decisions:

- **Manifest, not git history.** History analysis needs `fetch-depth: 0` on every job and lies about content
  (a rebase duplicated `0066` to `0068` with identical trees; `--follow` shows a rename as an edit). It also
  cannot run locally before a push. A schema re-derivation test cannot see this bug at all: a freshly migrated
  database is correct in every case above.
- **Fingerprint is a hash of the parsed AST with docstrings stripped, not of the file.** Docstring rewrites,
  comments, blank lines and `ruff format` do not fire it. Changed keywords, types, table names, removed bodies
  and added functions do.
- **Runs of adjacent imports are sorted** (`_sort_import_runs`), so a repo-wide isort sweep does not fire every
  migration at once.
- **`ast.dump` is not used.** It differs between Python minors (3.9.6 and 3.14.6 disagreed on every file), because
  later versions add `_fields` that render as empty values. `_canonical` skips fields that are `None`, `[]` or
  `()`, which makes the same file fingerprint identically across that span. CI and the image run 3.12; the
  manifest was generated on 3.14.6 and checked on 3.9.6.
- **Trade-off.** The manifest is in the repo, so it can be edited in the same commit as the migration. An
  `amended:` line with a written reason shows up in the diff, which is what the Architecture Review rule for
  migrations needs to read.

---

## 4. Where the boundary is

A migration is frozen from the moment its revision has been stamped on any database that will not replay it, not
from the moment it merges to `dev`. Booting the app runs Alembic to head, so that point arrives at the first
local `uvicorn` boot or image build, before any commit. A `dev` push is also a production deploy within hours.
CI cannot see either, so the rule splits:

- **CI enforces** that every migration file has a manifest line and that no fingerprint changes without an
  `amended:` line.
- **The developer** runs `python scripts/check_migration_freeze.py --write` when creating the migration, before it
  runs anywhere. The pre-commit hook and `tests/unit/test_migration_freeze.py` then catch a later edit.

A proposed `scripts/devbuild.sh` that would run `--write` and the check before every local deploy was never
written. It would move the freeze point from first commit to first run, which is the boundary `0082` crossed.

---

## 5. The escape hatch

The default answer is a new migration (`0034` for `0032`, `0083` for `0082`, `0089` for `0088`).
`tests/integration/test_migration_recovery.py::test_every_revision_is_re_runnable_after_a_crash` already forces
every revision to be idempotent, which a fix-forward needs. The failure message leads with that.

When editing is right, `python scripts/check_migration_freeze.py --amend <revision> --reason "..."` rewrites the
manifest line to `amended:<date>` plus the reason. Rules, all in `_amend`:

- `--write` adds lines only for revisions the manifest has never seen, so the routine command cannot launder an
  edit.
- `--amend` needs a reason of at least 30 letters (letters, not characters, so padding does not pass) and rejects
  placeholders such as `fix`, `wip`, `n/a`, `todo`. The reason answers one question: why is every database
  already stamped at this revision fine without this change?
- It refuses a revision that was never frozen (use `--write`) and one that matches the manifest.
- An already-amended line that changes again fails again. Each amendment is its own decision.

Current amended lines are `0036`, `0088` (downgrade only), `0109` and `0116` (downgrade only).

---

## 6. The complementary rule: data migrations must be named in a test

Schema drift tests (`tests/unit/test_migrations.py::TestTheMigratedSchemaMatchesTheORM`,
`TestUpgradingAnOldInstall`, `tests/unit/test_migration_initial.py`) already exist. Do not add another. They
cannot see two things: row rewrites (`compare_metadata` compares schema), and a database stamped by an older
version of a file.

So `test_every_data_migration_is_named_in_a_test` requires that a migration whose code calls `execute` or
`bulk_insert` has its revision id appear in some test file. `UNTESTED_DML` is empty and must not grow. `0038`,
the last gap, is covered by `test_migrations.py::TestMigration0038DropsTheWatchHistoryMirror`.

Limit: a developer who writes a migration against the wrong storage shape usually writes the test against the
same wrong shape. `test_migrations.py::_write_setting` is the shared seeding helper that writes the real
`{"v": ...}` envelope so the easier shape is not available for settings. The rule forces the question; it proves
nothing.

---

## 7. The code

- **7.1 `scripts/check_migration_freeze.py`.** Standard library only, runs on 3.9+. Beyond §3 and §5, `check`
  also fails on: a migration with no manifest line (tells you to run `--write`); a manifest line whose file is
  gone (deleting an applied migration strands stamped databases, since Alembic can no longer resolve the
  revision); two files declaring one revision; one revision listed twice in the manifest; and a malformed line.
  When every one of at least 5 frozen migrations mismatches at once, it reports one interpreter problem
  (`_systemic_problem`) instead of N edits, and says not to regenerate the manifest to get green, because that
  would bless any real edit hiding among them. Run on CI's 3.12 first.
- **7.2 CI.** A step in the existing `lint` job, named "No merged migration's content has changed". No new job:
  `master` requires `lint`, `test-python`, `test-web` and `e2e`, and renaming a required context is what blocked
  the v1.7.0 release PR with every check green. The check also runs inside `test-python` through the test file.
- **7.3 Pre-commit.** A local `migration-freeze` hook in `.pre-commit-config.yaml` running
  `python3 scripts/check_migration_freeze.py` on changes under `shortlist/server/db/alembic/`. `python3` because
  a `language: system` hook inherits whatever PATH pre-commit launched with.
- **7.4 `tests/unit/test_migration_freeze.py`.** Classes: `TestTheFingerprintIgnoresWhatDoesNotRun`,
  `TestTheFingerprintSurvivesAPythonUpgrade` (asserts the empty-field property with a patched AST, since there is
  no golden literal to pin), `TestTheCheckerCatchesTheRealThing` (runs the script against a sandbox copy), and the
  data-migration coverage test from §6.

---

## 8. Proving the check works

The tests in §7.4 cover each case: the committed repo passes; an edited migration fails and names itself; a new
migration with no line fails; a deleted one fails; `--write` still fails on an edited migration; `--amend` refuses
empty, placeholder and short reasons; a docstring, comment, blank-line, reformat or import-order change leaves
the fingerprint alone; a changed keyword, type, table name, removed body or added function changes it.

Two properties are worth breaking the code to confirm after touching the script:

- `test_write_never_launders_an_edit`: make `--write` check its own in-memory entries instead of re-reading the
  manifest. It must fail.
- The docstring case of `test_a_change_that_cannot_alter_behaviour_keeps_the_fingerprint`: remove
  `_strip_docstrings`. It must fail, since a check that fires on prose gets switched off.

---

## 9. What could regress

False fires, with the answer to each:

1. **Paired edit to `0001_initial`.** Routine here and the largest source. Answer with `--amend`; do not exempt
   `0001`, which is the most consequential migration in the tree.
2. **A migration corrected on an unpushed branch after its first commit.** Indistinguishable from a real bug.
   The question worth forcing is whether a local boot or build has already run it.
3. **A `downgrade()`-only correction.** Safe, because downgrade code is read at downgrade time, but it fires.
   One-line reason.
4. **A repo-wide `ruff format` or `ruff check --fix`.** Absorbed by the fingerprint and the import sort.
5. **A Python release that changes the AST in a way `_canonical` does not absorb.** Invalidates every line at
   once, which `_systemic_problem` and the property tests in `TestTheFingerprintSurvivesAPythonUpgrade` exist to
   catch.
6. **`--write` forgotten.** Fails with a one-command fix.

The risk the design does not remove is `--amend` becoming reflexive. Any diff that changes a migration goes to
Architecture Review, and an `amended:` line is what that review should read first.

---

## 10. Open questions

- Unverified: whether `0078` and `0081` ran on the production database before their edits. Git history cannot
  show it. For `0070` the commit message says so.
- **Python versions.** No 3.12 interpreter was available when the manifest was generated; the fingerprint is
  checked in CI on 3.12 on every run.
