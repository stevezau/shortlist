# Shortlist

This file is for coding agents and the people steering them. Every tool reads it; Claude Code reaches it
through `.claude/CLAUDE.md`.

A private, AI-curated "Picked for You" row for every person on a Plex server. One Docker container: FastAPI
backend, React SPA and SQLite, around a pure-Python engine. For each person it reads their watched set from the
PMS (via their share's server token), finds similar titles on TMDB (plus optional AI web search), ranks and
explains them in code, and writes a per-person Plex collection that share filters hide from everyone else. The
server runs the engine on its own nightly schedule (APScheduler). MCP assistant access
(`shortlist/server/assistant*`) is off unless `SHORTLIST_MCP_URL` is set.

[ARCHITECTURE.md](ARCHITECTURE.md) is the ten-minute tour. Deeper notes live in `.claude/docs/`; the planner
and scout read the ones a task needs.

Environment-specific notes live in the gitignored `CLAUDE.local.md` and `.claude/docs/local/`. Keep hostnames,
IPs and personal paths out of everything committed.

## Commands

```bash
# Backend
pip install -r requirements.lock && pip install -e ".[dev]"   # lock first: same versions the image ships
pytest tests/unit/engine/rows/test_foo.py   # one file while editing (see Testing)
pytest -m e2e                   # Playwright vs an in-process app + fake_plex; rebuild web/dist first
ruff check . --fix && ruff format .

# Regenerate requirements.lock whenever pyproject's dependencies change. Dependabot's pip PRs bump pyproject
# only, and .github/workflows/dependabot-lock.yml runs this command on their branch. Resolves for the image's
# interpreter/OS, so it is safe to run anywhere. CI's lint job fails on a lock that misses a dependency or holds
# a version pyproject doesn't allow.
uv pip compile pyproject.toml \
  --extra anthropic --extra openai --extra google --extra posters \
  --python-version 3.12 --python-platform linux \
  --output-file requirements.lock
# A transitive pin never moves by itself. .github/workflows/dependency-audit.yml audits the lock weekly; for a
# package it names, run the command above with `--upgrade-package <name>`.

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

## Testing

- While writing code, run no tests, only quick lint and type checks. Write the test with the code and run it once
  before pushing. A bug being debugged may run its one test as often as needed.
- Before pushing: the changed and covering test files, once, plus `ruff check . && ruff format --check .`.
- The full suite runs on GitHub, never locally, once per pull request: open it into `dev` as a draft straight
  away. `gh workflow run ci.yml --ref <branch>` is for releases and branches with no pull request.
- One pytest at a time. Every run fans out to xdist workers, and overlapping runs from several sessions have
  swapped a host to a halt. `.claude/hooks/pytest_serialize.py` denies a pytest while another is in flight;
  wait and retry.
- One push per review round. Once a pull request is open, wait for its CI run to finish (and `ai-review`, which
  runs once the pull request is out of draft), fix everything they report, then push once. A push while a run is
  going cancels it, and every push starts both again.
- Prove a test has teeth by breaking the code only when the logic is risky or subtle. Undo the break from a
  backup copy or by hand: `git checkout <file>` also wipes uncommitted work.

## Conventions

- Branches: `dev` is the working branch, and every green `dev` push publishes `ghcr.io/stevezau/shortlist:dev`.
  `master` moves only by a `dev` → `master` PR at release time, and `vX.Y.Z` tags go on `master`. Read
  `.claude/docs/release-and-branching.md` before promoting, tagging or touching branch protection.
- Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
- Settings live in the DB (`settings` table via `settings_store`). Env vars are one-time seeds migrated on first
  boot; infrastructure vars (`PORT`, `TZ`, `PUID`/`PGID`, `APP_BASE_PATH`) stay live.
- Every schema change ships an Alembic migration (`.agents/skills/write-migration/`).

## Rules by area

Read the rules file for the files you touch before editing them. Claude Code loads a rule when it reads a file
the rule covers, not when it creates one, so open the rule yourself before writing a new file.

- Anything that writes to Plex or plex.tv, or touches privacy, share filters, collections or restrictions:
  `.claude/rules/plex-safety.md`. Its write ordering is what keeps rows private: a run only spot-checks a few
  accounts afterwards, and blocks nothing.
- Python (`**/*.py`): `.claude/rules/python.md`; tests (`tests/**`, including scratch dirs and DB cleanup):
  `.claude/rules/testing.md`.
- Web app (`web/**`): `.claude/rules/frontend.md`.
- Shell scripts: `.claude/rules/shell.md`; Dockerfile and compose files: `.claude/rules/docker.md`.
- Behaviour users see (`shortlist/**`, `web/src/**`): `.claude/rules/docs.md`, docs change in the same PR.
- Every word a user reads: `.claude/rules/writing.md`. Code comments: `.claude/rules/commenting.md`.
- `shortlist/engine/AGENTS.md` and `web/AGENTS.md` hold what is only true in those folders.

## Team

Work is split across agents in `.claude/agents/`. Each file states the agent's goal, input, output and when it
is done. In tools that don't read that folder, follow the same split by hand.

- The main session is the orchestrator. It decides, dispatches and reviews; it doesn't do bulk reading, test
  runs or typing itself. For a whole issue, it follows `.agents/skills/deliver-issue/SKILL.md`; to review a
  pull request, `.agents/skills/review-pr/SKILL.md`, which never runs the pull request's code.
- `scout`: facts from the code with `file:line`, no opinions. Use it when an answer needs more than about five
  files.
- `planner`: turns an issue and the scout's facts into a plan. The owner approves it before any code.
- `implementer`: writes code and its tests from an approved plan. One at a time.
- `verifier`: runs tests, linters and builds; returns pass or fail and the failures only.
- Reviewers, run in parallel once the code passes:
  - `code-review`: the simplest code that works, reuse of what the repo has, fit with the architecture contract
    above, no one-offs, and tests that would fail if the code were wrong.
  - `safety-review`: privacy, Plex writes, identity, migrations, races.
  - `docs-review`: accurate and follows the writing rules.
  - `architecture-review`: structure, duplication, dead fallbacks, new coupling.

  Which reviewers a diff needs, and when CI runs `safety-review` on Opus, comes from
  `.claude/hooks/review_paths.py`; run `python3 .claude/hooks/review_paths.py` to list them for your branch.
  CI's `ai-review (dev)` runs them on the pull request's final diff, so a pull request merges into `dev` only with no
  HIGH finding open. A HIGH that a verify pass can't confirm doesn't block. The owner's `ai-review-override` label
  passes one push to a pull request into `dev` or `master`. The label is the owner's to add: a hook stops agents.

Each agent file pins the cheapest model that does its job well. The planner is Opus, and `safety-review` is
dispatched with `model: opus` on the triggers below. Never paste raw command output or whole files into the
main session. Agents never merge pull requests or push to `dev`, `main` or `master`, and never touch a real Plex
server. The owner merges in the GitHub UI. "Merge" in chat means "ready for me to merge".

`safety-review` on Opus is expensive, so spend it where bugs are expensive. Run it before a change reaches `dev`,
and fix its HIGH findings first, when the diff (CI approximates this list with `OPUS_SAFETY_PATHS`, which cannot see
non-path cases such as a release):

- touches privacy, share filters, restrictions, or anything that writes to Plex or plex.tv;
- adds or changes an Alembic migration;
- touches auth, secrets or tokens;
- reads or writes watch history or user identity (mapping one person's data onto another);
- reads an external system's storage directly (e.g. the PMS database);
- is a release (`dev` → `master`), whatever it contains.

Every other engine or server diff gets it on Sonnet.

## Where a new rule goes

When a review finds a mistake worth preventing, encode it at the highest rung that can hold it: a lint rule or
CI check, then a test, then a hook in `.claude/settings.json`, then a skill in `.agents/skills/`, and only last
a line in this file. Prose is a request; the rest are enforced.
