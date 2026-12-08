@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` may block you: a refused edit to a frozen migration (write a new migration
instead), or a refused stop while edited Python fails ruff or its tests (fix them; the gate lets go after three
tries).

A refused stop can also mean the reviewers your changes need have not run (dispatch them, see AGENTS.md). A
refused Bash command that merges a PR, calls the GitHub API or pushes `dev`, `main` or `master` stays refused: the
owner does those. To turn the reviewer check off for yourself, put `{"env": {"SHORTLIST_REQUIRE_REVIEWERS": "0"}}`
in the gitignored `.claude/settings.local.json`.
