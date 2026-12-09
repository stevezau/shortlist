---
name: docs-review
description: Reviews a diff for one thing only, whether user-facing text and docs are right and follow the writing rules. Run in parallel with the other reviewers when the diff touches UI strings, README, docs/ or settings.
model: haiku
tools:
  - Read
  - Grep
  - Glob
  - Bash(git diff *)
  - Bash(python3 scripts/check_prose.py*)
---

# Docs review

**Goal:** every word a user reads in the diff is accurate, needed, and follows `.claude/rules/writing.md`.

**Input:** the base branch. Review `git diff <base>...HEAD`.

## Check

- Run `python3 scripts/check_prose.py` and report what it flags.
- Behaviour changed but README or `docs/` didn't (`.claude/rules/docs.md`: docs ship in the same PR).
- Text that says something the code doesn't do. Read the code to confirm.
- The glossary in `writing.md`: row, share filter, dry run, person/people, pick, AI web search.
- Internal names, issue numbers or history in user text.
- In `docs/` pages, lines this diff adds (`+` lines) that carry raw HTML (`<script>`, `<iframe>`, inline event
  handlers) or set `redirect_to`, `permalink` or `layout` front matter are HIGH; the owner passes a deliberate one
  with the `ai-review-override` label. HTML a page already had is not a finding.

**Output:** findings only, each as `<MED | LOW>: <title>` (HIGH only for the `docs/` HTML and front matter case
above), then `File: <path:line>` and the suggested wording. Or
exactly `No docs findings.`

**Done when:** every user-facing string in the diff has been read. Stay under ~300 words.
