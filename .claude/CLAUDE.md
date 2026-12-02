# Shortlist

A private, AI-curated "Picked for You" row for every person on a Plex server. One Docker container: FastAPI
backend, React SPA and SQLite, around a pure-Python engine. For each person it reads their watched set from the
PMS (via their share's server token), finds similar titles on TMDB (plus optional AI web search), ranks and
explains them in code, and writes a per-person Plex collection that share filters hide from everyone else. The
server runs the engine on its own nightly schedule (APScheduler). MCP assistant access
(`shortlist/server/assistant*`) is off unless `SHORTLIST_MCP_URL` is set.

Before feature work, read:

- [docs/shortlist-design.md](docs/shortlist-design.md): product and UX (wizard, screens, engine, privacy).
- [docs/shortlist-architecture.md](docs/shortlist-architecture.md): repo layout, DB schema, API surface, CI.
- [docs/jobs-and-runs-design.md](docs/jobs-and-runs-design.md): runs vs. jobs, the durable queue, the delivery
  ledger. Its §12 audits every state change for whether it actually reaches Plex; read it before touching any
  handler that changes who can see what, because that is where this codebase's recurring bug lives.

Other design records in `docs/` (read when working in that area): `watching-account-transfer-design.md`,
`watch-signals-design.md`, `issue-137-custom-seasons.md`, `discussion-124-seasonal-rows.md`,
`discussion-138-ai-custom-rows.md`, `issue-191-requests-row-early-refresh-design.md`,
`plans/row-editor-cleanup-design.md`, `migration-ci-design.md`, `release-and-branching.md`.
`docs/review-backlog.md` holds every unfixed review finding. `docs/history-from-user-docs/` keeps background
that was cut from the user docs.

Environment-specific notes live in the gitignored `CLAUDE.local.md` and `.claude/docs/local/`. Keep hostnames,
IPs and personal paths out of everything committed.

## Commands

```bash
# Backend
pip install -r requirements.lock && pip install -e ".[dev]"   # lock first: same versions the image ships
pytest tests/unit/test_foo.py   # one file while editing (see Testing)
pytest -m e2e                   # Playwright vs an in-process app + fake_plex; rebuild web/dist first
ruff check . --fix && ruff format .

# Regenerate requirements.lock whenever pyproject's dependencies change (Dependabot's pip PRs bump pyproject
# only). Resolves for the image's interpreter/OS, so it is safe to run anywhere. CI's lint job fails on a lock
# that misses a dependency or holds a version pyproject doesn't allow.
uv pip compile pyproject.toml \
  --extra anthropic --extra openai --extra google --extra posters \
  --python-version 3.12 --python-platform linux \
  --output-file requirements.lock

# Frontend
pnpm -C web install
pnpm -C web dev              # Vite on :5173, proxies /api to :5959 (SHORTLIST_API_PROXY overrides)
pnpm -C web test             # vitest
pnpm -C web build

# Dev server: throwaway config, safe mode, port 5960. Refuses to start if a running container already mounts
# that config dir (two schedulers on one DB duplicate real Plex writes).
bash scripts/devrun.sh       # PORT=, SHORTLIST_CONFIG=, SHORTLIST_DRY_RUN=0 override
SHORTLIST_CONFIG=./devconfig uvicorn --factory shortlist.server.main:create_app --reload --port 5960

docker build -t shortlist:dev .   # multi-stage: node web build, then python runtime
```

## Architecture contract

```
shortlist/engine/   pure library; never imports shortlist/server/. Takes config dataclasses + clients, returns reports
shortlist/server/   FastAPI + SQLAlchemy/Alembic + APScheduler + SSE: the thin adapter over the engine
web/                React + Vite + TS + Tailwind + shadcn/ui; API types generated from OpenAPI
tests/fakes/        fake_plex.py: stub PMS + plex.tv, so e2e runs the full wizard with no real server
```

Python 3.12 is the only interpreter the image ships and CI tests.

## Plex safety

`.claude/rules/plex-safety.md` governs every code path that writes to Plex or plex.tv. Its write ordering is
what keeps rows private, and nothing checks it after the fact, so read it before touching privacy, share
filters, collections or restrictions.

## Testing

- Write the test first (`superpowers:test-driven-development`), then run only that file or `-k <name>`. Running
  the whole suite mid-edit is what made testing slow; one file takes seconds.
- The full suite runs on GitHub, never locally: push a branch, then `gh workflow run ci.yml --ref <branch>`.
  A branch run publishes nothing. A green branch run is the bar before pushing `dev`, and the `dev` push of that
  same commit then skips the tests and only publishes.
- One pytest at a time. Every run fans out to xdist workers, and overlapping runs from several sessions have
  swapped a host to a halt. `.claude/hooks/pytest-serialize.sh` denies a pytest while another is in flight;
  wait and retry.
- Locally, before pushing: the scoped test files plus `ruff check . && ruff format --check .`.
- Prove a test has teeth by breaking the code only when the logic is risky or subtle. Undo the break from a
  backup copy or by hand: `git checkout <file>` also wipes uncommitted work.
- Test conventions, scratch directories and database cleanup: `.claude/rules/testing.md`.

## Conventions

- Branches: `dev` is the working branch, and every green `dev` push publishes `ghcr.io/stevezau/shortlist:dev`.
  `master` moves only by a `dev` → `master` PR at release time, and `vX.Y.Z` tags go on `master`. Read
  `.claude/docs/release-and-branching.md` before promoting, tagging or touching branch protection.
- Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
- Settings live in the DB (`settings` table via `settings_store`). Env vars are one-time seeds migrated on first
  boot; infrastructure vars (`PORT`, `TZ`, `PUID`/`PGID`, `APP_BASE_PATH`) stay live.
- Every schema change ships an Alembic migration.
- Docs follow `.claude/rules/docs.md`: README, docs and reference change in the same PR as the feature.
- Every word a user reads (docs, README, UI strings, notifications, row names) follows `.claude/rules/writing.md`.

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
