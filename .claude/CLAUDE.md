@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` may block you:

- A refused edit to a frozen migration (write a new migration instead).
- A stop while the Python you edited fails ruff or its tests (fix them; the gate lets go after three tries).
- A stop before the reviewers the branch's diff needs have run (set in `.claude/settings.json`;
  `{"env": {"SHORTLIST_REQUIRE_REVIEWERS": "0"}}` in the gitignored `.claude/settings.local.json` turns it off).
- A command that merges a pull request (`gh pr merge`, `gh api`), reviews one (`gh pr review`), force pushes, pushes
  to `dev` or `master`, or applies the `ai-review-override` label. The owner does these in the GitHub UI. It is a
  speed bump, not a boundary.
