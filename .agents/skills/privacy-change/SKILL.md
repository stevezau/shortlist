---
name: privacy-change
description: Use when a change touches privacy, share filters, restrictions, collections, labels, or anything that writes to Plex or plex.tv, or any handler that changes who can see what.
---

# Change privacy or Plex writes

A wrong change shows one person's row to someone else, and a run only spot-checks afterwards.

1. Read `.claude/rules/plex-safety.md`, then the `.claude/docs/plex-safety-evidence.md` section for each rule you
   touch.
2. Name the state change (who can see what) and the code that writes it to Plex or plex.tv. Ask the "Mutation
   audit" question in `.claude/docs/jobs-and-runs-design.md`: does the write happen, and when? Check row delete,
   rename, audience change, disabled account and failed run.
3. A new status or summary must say only what it actually read, and must not hide a failure its sibling list
   reports.
4. Tests: property tests for filter code (`tests/unit/engine/plex/test_privacy.py`,
   `test_privacy_filter_semantics.py`); flows on `tests/fakes/fake_plex.py`; write order as in
   `tests/unit/engine/test_pipeline_privacy_order.py`; a new PMS or plex.tv response shape needs a recorded
   fixture.
5. After the scoped tests, do a dry run on `bash scripts/devrun.sh`. Never a real Plex server, production config
   or port 5959. If a live probe seems needed, ask the owner.
6. Record new measurements in the evidence file and update user docs if behaviour changed.
7. Run `safety-review` with `model: opus` before the change reaches `dev`; fix HIGH first. The PR says which rules
   the change touches and which tests prove them.
