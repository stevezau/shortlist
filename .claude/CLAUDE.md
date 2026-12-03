@../AGENTS.md

# Claude Code only

Hooks in `.claude/settings.json` run around every session: ruff after each Python edit, a refusal for edits that
change a frozen migration, and a Stop gate that keeps a session, or a subagent such as the implementer, from
finishing while the Python it edited fails ruff or its tests (`SHORTLIST_STOP_GATE=0` turns the gate off). Skills in `.agents/skills/` are linked as
`.claude/skills/`.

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
