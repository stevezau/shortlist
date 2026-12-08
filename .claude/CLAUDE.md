@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` may block you:

- A refused edit to a frozen migration (write a new migration instead).
- A stop while the Python you edited fails ruff or its tests (fix them; the gate lets go after three tries).
- A stop before the reviewers the branch's diff needs have run (set in `.claude/settings.json`;
  `{"env": {"SHORTLIST_REQUIRE_REVIEWERS": "0"}}` in the gitignored `.claude/settings.local.json` turns it off).
- A command that merges a pull request or pushes to `dev` or `master` (the owner merges in the GitHub UI; a
  speed bump, not a boundary).
