---
name: write-migration
description: Use when a change needs an Alembic migration (any schema change, or a rewrite of existing rows), or when you are about to edit an existing file under shortlist/server/db/alembic/versions/.
---

# Write an Alembic migration

A migration that has run on a database is never replayed there, so editing it changes fresh installs only.

1. Number from the real head: `git fetch origin`, then
   `git ls-tree --name-only origin/dev shortlist/server/db/alembic/versions/ | tail -1`. Two children of one parent
   make two heads and the container won't boot.
2. Create `versions/<NNNN>_<what_it_does>.py` with `revision`, `down_revision` set to the head, shaped like the
   newest one.
3. `env.py` wraps each revision and its stamp in one transaction: no commit, `VACUUM` or `autocommit_block`. Still
   keep `upgrade()` idempotent, since older databases can hold a change with no stamp: inspect before each add or
   drop (`_columns` in `0116_requests_early_refresh.py`) and never return early on `has_table`. A backfill selects
   the rows that still need it, so it runs even when its column already exists.
4. Update the ORM model in the same change.
5. A data rewrite needs a test that builds the parent revision (`upgrade_to` or `command.upgrade`, spelled out),
   seeds rows in the shape the product writes, upgrades and asserts. Seed settings with
   `tests/migration_helpers.py::write_setting` (stored as `{"v": value}`).
6. Stamp: `python scripts/check_migration_freeze.py --write`.
7. `pytest tests/unit/server/db/test_migrations.py tests/unit/repo/test_migration_freeze.py tests/integration/test_migration_recovery.py -q`.

To fix an existing migration, write a new one that repairs forward. If a frozen one truly must change, stop and
give the owner the reason every database already stamped is fine without it. The owner edits it and runs
`python scripts/check_migration_freeze.py --amend <NNNN> --reason "..."`.
