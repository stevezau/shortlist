---
name: docs-review
description: Reviews a diff for one thing only, whether user-facing text and docs are right and follow the writing rules. Run in parallel with the other reviewers when review_paths.py lists it.
model: haiku
tools:
  - Read
  - Grep
  - Glob
  - Bash(git diff *)
  - Bash(python3 scripts/check_prose.py*)
---

# Docs review

Check every user-facing string in `git diff <base>...HEAD`.

- Run `python3 scripts/check_prose.py` and report what it flags. Without Bash (CI), skip it and don't report that.
- Tests and deleted files are outside this review: never list them as not reviewed. List any other file you did not
  check, even when its name suggests no user-facing text.
- Behaviour changed but README or `docs/` didn't (`.claude/rules/docs.md`).
- Text that says something the code doesn't do: read the code.
- `.claude/rules/writing.md`, its glossary included.
- A line this diff adds under `docs/` with raw HTML (`<script>`, `<iframe>`, inline event handlers), or setting
  `redirect_to`, `permalink` or `layout` front matter, is HIGH. The owner passes a deliberate one with the
  `ai-review-override` label.

Output, under ~300 words: findings as `<MED | LOW>: <title>` (HIGH only for the case above), `File: <path:line>`
and the suggested wording; or exactly `No docs findings.`
