---
name: scoped-tests
description: Use when you need to know which tests to run for a change, before running pytest or vitest, and before pushing a change.
---

# Run the tests that cover a change

Run these once, before pushing. The full suite runs on GitHub, never locally.

1. Test files you changed.
2. For `shortlist/<folders>/<name>.py`: `test_<name>.py` and `test_*_<name>*.py` in `tests/unit/<folders>/`. Also
   look in `tests/integration/`.
3. Nothing by name: `rg -l "shortlist\.<package>\.<name>\b|from shortlist\.<package> import .*\b<name>\b" tests/`,
   where `<package>` is the folders joined by dots.
4. Web: `pnpm -C web test <part of a test file's path>` (no `--`, which runs every test), `pnpm -C web lint`,
   `pnpm -C web exec tsc -b` (`tsc --noEmit` skips the test files).
5. User-facing text: `python scripts/check_prose.py`.
6. A test file or a `*_support.py` changed: `tests/unit/repo/test_shared_helpers_live_in_support_modules.py`. A new
   file in `tests/fixtures/`: `tests/unit/repo/test_fixture_index.py`. They read the whole tree, so steps 2 and 3
   never find them.

Then `pytest <files> -q` and `ruff check . && ruff format --check .`. Add `-m e2e` only for the wizard or a flow it
covers, after `pnpm -C web build` (or it tests a stale app).

A green scoped run is enough to push. Open the PR as a draft straight away for the full suite; for a release or a
branch with no PR, `gh workflow run ci.yml --ref <branch>`.
