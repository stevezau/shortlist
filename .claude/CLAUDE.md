@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` may block you: a refused edit to a frozen migration (write a new migration
instead), or a refused stop while edited Python fails ruff or its tests (fix them; the gate lets go after three
tries).
