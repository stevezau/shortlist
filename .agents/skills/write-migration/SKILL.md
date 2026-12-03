---
name: write-migration
description: Use when a change needs an Alembic migration (any schema change, or a rewrite of existing rows), or when you are about to edit an existing file under shortlist/server/db/alembic/versions/.
---

# Write an Alembic migration

Every schema change ships a migration. A migration that has run on a database is never replayed there, so
editing it later changes fresh installs only. The design is in `.claude/docs/migration-ci-design.md`.

## Steps

1. Number it from the real head, not your checkout's: `git fetch origin`, then
   `git ls-tree --name-only origin/dev shortlist/server/db/alembic/versions/ | tail -1`. Two migrations with the
   same parent give two heads, and the container refuses to boot.
2. Create `shortlist/server/db/alembic/versions/<NNNN>_<what_it_does>.py` with `revision = "<NNNN>"` and
   `down_revision` set to the head. Copy the shape of the newest migration there.
3. Make `upgrade()` idempotent: inspect before you add or drop (see the `_columns` helper in recent
   migrations). `tests/integration/test_migration_recovery.py` replays every revision after a simulated crash.
4. Update the ORM model in the same change. `tests/unit/test_migrations.py::TestTheMigratedSchemaMatchesTheORM`
   fails on any drift.
5. If the migration rewrites rows (`execute`, `bulk_insert`), name its revision in a test that seeds rows in the
   shape the product really writes. Settings are stored as `{"v": value}`: seed them with
   `tests/unit/test_migrations.py::_write_setting`. `test_every_data_migration_is_named_in_a_test` enforces the
   naming; it cannot check the shape.
6. Stamp it: `python scripts/check_migration_freeze.py --write`. The pre-commit hook refuses the commit without
   it.
7. Run `pytest tests/unit/test_migrations.py tests/unit/test_migration_freeze.py -q`.

## Fixing a migration that already exists

The answer is almost always a new migration that repairs forward (`0034` fixed `0032`, `0083` fixed `0082`). A
hook denies edits that change a frozen migration's executable content; docstrings and comments are fine.

Edit a frozen one only when you can answer, in writing, why every database already stamped at that revision is
fine without the change. Then: `python scripts/check_migration_freeze.py --amend <NNNN> --reason "<that answer>"`.

A migration is a Architecture Review trigger: run it before the change goes to `dev`.
