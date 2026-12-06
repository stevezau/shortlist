---
name: privacy-change
description: Use when a change touches privacy, share filters, restrictions, collections, labels, or anything that writes to Plex or plex.tv, or any handler that changes who can see what.
---

# Change privacy or Plex writes

A wrong change can show one person's row to someone else, and nothing checks it afterwards. The rules are in
`.claude/rules/plex-safety.md`. Do not copy them into code comments or the PR. Link them.

## Read first

1. `.claude/rules/plex-safety.md`, all of it.
2. The section of `.claude/docs/plex-safety-evidence.md` for each rule your change touches. It holds the
   measurements and fixtures behind the rule.
3. `.claude/docs/jobs-and-runs-design.md` section 12, the mutation audit. It is where this codebase's recurring
   bug lives: a state change that never reaches Plex, or a screen that claims a guarantee it did not read.

## Steps

1. Find the state change. Name what changes who can see what, and which code path writes it to Plex or plex.tv.
2. Ask section 12's question of it: does the Plex action actually happen, and when? Check the paths a row
   delete, a rename, an audience change, a disabled account and a failed run each take.
3. If it adds a status or summary, ask what it actually read. A summary must not hide a failure its sibling list
   reports.
4. Keep the write ordering: sweep, deliver unpromoted, merge excludes, then promote. Merge into the current
   filter, never rebuild it. Touch only collections labelled `shortlist_`. Take `dry_run` and emit an `events`
   row.
5. Write the tests first (`.claude/rules/testing.md`):
   - Filter parse, merge and serialize code gets hypothesis property tests, with the round trip as the property.
     Examples are in `tests/unit/test_privacy.py` and `tests/unit/test_privacy_filter_semantics.py`.
   - Flow tests use `tests/fakes/fake_plex.py`. A new PMS or plex.tv response shape needs a recorded fixture in
     `tests/fixtures/`.
   - Assert the order of writes with the pattern in `tests/unit/test_pipeline_privacy_order.py`.
6. Run the scoped tests (`scoped-tests` skill), then a dry run on the dev server (`bash scripts/devrun.sh`).
   Never run against a real Plex server, production config or port 5959. If a live probe seems needed, stop and
   ask the owner.
7. Update `.claude/docs/plex-safety-evidence.md` if you learned a measurement, and the user docs
   (`.claude/rules/docs.md`) if behaviour changed.

## Review

- Run `privacy-lens` on the diff. It is always required here.
- Run `Architecture Review` before the change reaches `dev`. Fix HIGH findings first. Plex-safety violations are
  always HIGH.
- Say in the PR which rules the change touches and which tests prove them.
