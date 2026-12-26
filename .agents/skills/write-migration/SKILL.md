---
name: write-migration
description: Use when a change needs an Alembic migration (any schema change, or a rewrite of existing rows), or when you are about to edit an existing file under shortlist/server/db/alembic/versions/.
---

# Write an Alembic migration

Every schema change ships a migration. A migration that has run on a database is never replayed there, so
editing it later changes fresh installs only. The rules are in the docstring of
`scripts/check_migration_freeze.py`.

## Steps

1. Number it from the real head, not your checkout's: `git fetch origin`, then
   `git ls-tree --name-only origin/dev shortlist/server/db/alembic/versions/ | tail -1`. Two migrations with the
   same parent give two heads, and the container refuses to boot.
2. Create `shortlist/server/db/alembic/versions/<NNNN>_<what_it_does>.py` with `revision = "<NNNN>"` and
   `down_revision` set to the head. Copy the shape of the newest migration there.
3. `env.py` runs each revision in one transaction with its version stamp, so a revision must not commit, `VACUUM`
   or use `autocommit_block`. Keep `upgrade()` idempotent all the same: databases from older versions can hold a
   revision's changes with no stamp. Inspect before you add or drop (the `_columns` helper in
   `0116_requests_early_refresh.py`), guard every step on its own, and never return early on `has_table`. A backfill selects the rows that still need
   it, so it also runs when the column it fills is already there.
   `tests/integration/test_migration_recovery.py` stops each revision just before its stamp, and re-runs each one
   over its own schema.
4. Update the ORM model in the same change. `tests/unit/server/db/test_migrations.py::TestTheMigratedSchemaMatchesTheORM`
   fails on any drift.
5. If the migration rewrites rows (`execute`, `bulk_insert`), write a test that builds its parent revision
   (`upgrade_to` or `command.upgrade` with the revision spelled out), seeds rows in the shape the product really
   writes, upgrades and asserts. Settings are stored as `{"v": value}`: seed them with
   `tests/migration_helpers.py::write_setting`.
   `tests/unit/repo/test_migration_freeze.py::test_every_data_migration_has_a_test_that_starts_from_its_parent`
   enforces the parent revision; it cannot check the seeded shape or the assertions.
6. Stamp it: `python scripts/check_migration_freeze.py --write`. The pre-commit hook refuses the commit without
   it.
7. Run `pytest tests/unit/server/db/test_migrations.py tests/unit/repo/test_migration_freeze.py -q`.

## Fixing a migration that already exists

The answer is almost always a new migration that repairs forward. A hook denies edits that change a frozen
migration's executable content; docstrings and comments are fine.

You can't edit a frozen one. If it truly must change, stop and give the owner the reason in writing: why every
database already stamped at that revision is fine without the change. The owner makes the edit, then runs
`python scripts/check_migration_freeze.py --amend <NNNN> --reason "<that answer>"`.
