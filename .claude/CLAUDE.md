@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` may block you: a refused edit to a frozen migration (write a new migration
instead), or a refused stop while edited Python fails ruff or its tests (fix them; the gate lets go after three
tries, and `SHORTLIST_STOP_GATE=0` turns it off).

## Architecture Review

The agent (`.claude/agents/architecture-review.md`) is expensive, so spend it where bugs are expensive. Run it
before pushing `dev`, and fix its HIGH findings first, when the diff:

- touches privacy, share filters, restrictions, or anything that writes to Plex or plex.tv;
- adds or changes an Alembic migration;
- touches auth, secrets or tokens;
- reads or writes watch history or user identity (mapping one person's data onto another);
- reads an external system's storage directly (e.g. the PMS database);
- is a release (`dev` → `master`), whatever it contains.

Skip it for UI-only, docs, logging, comment, test-only and dependency-bump changes; CI covers those.
