# Shortlist

A private "Picked for You" row for every person on a Plex server: a pure-Python engine, a FastAPI server with
SQLite, and a React SPA, in one Docker container. [ARCHITECTURE.md](ARCHITECTURE.md) is the tour; deeper notes are
in `.claude/docs/`.

Environment notes live in the gitignored `CLAUDE.local.md` and `.claude/docs/local/`. Keep hostnames, IPs and
personal paths out of everything committed.

## Commands

```bash
python3.12 -m venv .venv && source .venv/bin/activate          # 3.12 is what ships and what CI tests
pip install -r requirements.lock && pip install -e ".[dev]"   # lock first
pytest tests/unit/engine/rows/test_placeholders.py            # one file (see Testing)
pytest -m e2e                                                 # needs `pnpm -C web build` first
ruff check . --fix && ruff format .

pnpm -C web install
# Vite proxies to :5959, which may be a live server: every click is real.
SHORTLIST_API_PROXY=http://localhost:5960 pnpm -C web dev
# Throwaway config, safe mode, port 5960. Use it instead of running uvicorn by hand.
bash scripts/devrun.sh
python scripts/fetch_model.py   # the small model behind "titles alike", into .model/ (the image bakes it in)

# After any dependency change in pyproject.toml (CI's lint job fails on a stale lock):
uv pip compile pyproject.toml \
  --extra anthropic --extra openai --extra google --extra posters --extra vectors \
  --python-version 3.12 --python-platform linux \
  --output-file requirements.lock
# A transitive pin never moves by itself. For a package the weekly dependency audit names, add
# `--upgrade-package <name>`.
```

## Architecture contract

`shortlist/engine/` is a pure library and never imports `shortlist/server/`. It takes config dataclasses and clients
and returns reports. `shortlist/server/` is the thin adapter over it.

## Testing

- While writing code, run only lint and type checks. Run the changed and covering test files once before pushing
  (`scoped-tests` skill). A bug being debugged may run its one test as often as needed.
- The full suite runs on GitHub, never locally, once per pull request: open it into `dev` as a draft straight away.
  For a release, or a branch with no pull request: `gh workflow run ci.yml --ref <branch>`.
- One pytest at a time on a machine (a hook refuses a second).
- One push per review round. With a pull request open, wait for CI and `ai-review` (starts once it leaves draft),
  fix everything they report, then push once. A push mid-run cancels both.
- If you break code to prove a test fails, undo it by hand: `git checkout <file>` also wipes uncommitted work.

## Conventions

- `dev` is the working branch, and every green `dev` push publishes `ghcr.io/stevezau/shortlist:dev`. `master` moves
  only by a `dev` → `master` PR at release, and `vX.Y.Z` tags go on `master`. Read
  `.claude/docs/release-and-branching.md` before promoting, tagging or touching branch protection.
- Conventional Commits.
- Every schema change ships an Alembic migration (`write-migration` skill).
- Read `.claude/rules/` for the files you touch. Claude Code loads a rule when it reads a covered file, not when it
  creates one. Before anything that writes to Plex or plex.tv, or touches privacy or share filters, read
  `plex-safety.md`: its write ordering is what keeps rows private, and no later check blocks a leak.
- Docs change in the same PR as behaviour users see (`docs.md`); words users read follow `writing.md`.

## Agents

- Agents never push `dev`, `main` or `master`, never add the `ai-review-override` label, and never touch a real Plex
  server. The owner merges in the GitHub UI. "Merge" in chat means "ready for me to merge".
- The one merge an agent makes is `python3 scripts/merge_low_risk.py <number>`, on its own pull request, once CI and
  `ai-review` are done and nothing is left to fix. It merges low-risk changes into `dev` and says why anything else
  waits for the owner. A refusal is final: don't split or reword a change to get past it.
- The main session orchestrates the agents in `.claude/agents/` (map: `.claude/README.md`): it decides, delegates
  and reviews. For an issue follow the `deliver-issue` skill (the owner approves the plan before any code); for a
  pull request, `review-pr`, which never runs the pull request's code. Skills are in `.agents/skills/`.
- A PR merges into `dev` only with no HIGH finding from `ai-review` still open (one a verify pass can't confirm
  doesn't block). `python3 .claude/hooks/review_paths.py` lists the reviewers your branch needs.

Dispatch `safety-review` with `model: opus`, before the change reaches `dev`, and fix its HIGH findings first, when
the diff (CI approximates this list with `OPUS_SAFETY_PATHS`):

- touches privacy, share filters, restrictions, or anything that writes to Plex or plex.tv;
- adds or changes an Alembic migration;
- touches auth, secrets or tokens;
- reads or writes watch history or user identity (mapping one person's data onto another);
- reads an external system's storage directly (e.g. the PMS database);
- is a release (`dev` → `master`), whatever it contains.

Every other engine or server diff gets it on Sonnet.

## Where a new rule goes

Encode a mistake worth preventing at the highest rung that can hold it: a lint rule or CI check, then a test, then
a hook, then a skill, and only last a line of prose.
