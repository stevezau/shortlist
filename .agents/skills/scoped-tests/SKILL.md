---
name: scoped-tests
description: Use when you need to know which tests to run for a change, before running pytest or vitest, and before pushing a change.
---

# Run the tests that cover a change

The full suite runs on GitHub, never locally. Locally you run only what covers your change, which takes
seconds. Run it once, before pushing; while writing code, run only lint and type checks. A bug being debugged
may run its one test as often as needed.

## Pick the files

1. Test files you changed: run them.
2. For each changed module `shortlist/<area>/<name>.py`, look in `tests/unit/<area>/`, for
   `test_<name>.py` and `test_*_<name>*.py` first. Run what covers the change.
3. If nothing matches by name, find the tests that import the module:
   `rg -l "from shortlist\.<area>\.<name> import|import shortlist\.<area>\.<name>" tests/`.
4. Web changes: `pnpm -C web test -- <path or name filter>`, plus `pnpm -C web lint` and
   `pnpm -C web exec tsc -b`. `tsc --noEmit` misses the test files; CI won't.
5. User-facing text (README, the changelog, `docs/`, UI strings, strings in `shortlist/`): `python scripts/check_prose.py`.

## Run them

- `pytest <files> -q`, or `-k <name>` while iterating on one test.
- One pytest at a time on a shared host. A hook denies a second run; wait and retry.
- Never `-m e2e` unless the change is in the wizard or a flow e2e covers. It needs a fresh `pnpm -C web build`
  first, or it tests a stale SPA.
- Then `ruff check . && ruff format --check .`.

## When it's enough

A green scoped run is the bar for a push. The full suite runs on the pull request, so open it as a draft
straight away. For a release or a branch with no pull request, start it by hand:
`gh workflow run ci.yml --ref <branch>`.
