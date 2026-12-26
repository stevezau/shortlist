# Contributing to Shortlist

Shortlist changes other people's Plex views, so write-path changes get a strict review.

New here? [ARCHITECTURE.md](ARCHITECTURE.md) is a ten-minute tour of how it fits together.

Using an AI coding tool? Read [AI_POLICY.md](AI_POLICY.md) first; the agent setup it describes is already in the repo.
Security problems go through [SECURITY.md](SECURITY.md), never a public issue.

## Dev setup

You need Python 3.12 (what the image ships), Node 22 and pnpm.

```bash
# Backend (the lock first, so you get the versions the image ships)
python3.12 -m venv .venv && source .venv/bin/activate   # devrun.sh uses .venv
pip install -r requirements.lock && pip install -e ".[dev]"
pytest tests/unit/engine/rows/test_foo.py     # while editing: just the file you're working on
pytest -m e2e                     # needs `pnpm -C web build` and `playwright install chromium` first
ruff check . --fix && ruff format .

# Frontend
pnpm -C web install
pnpm -C web dev                   # Vite on :5173, proxies /api, /assistant/grants and /assistant/oauth
                                  # to :5959 (or SHORTLIST_API_PROXY)
pnpm -C web test && pnpm -C web build

# Run the app against a throwaway config in safe mode, on port 5960
bash scripts/devrun.sh
```

Run the test files that cover your change; the pull request's CI runs the full suite. If you change dependencies in
`pyproject.toml`, regenerate `requirements.lock` (the command is in `AGENTS.md`).

## Rules

1. `shortlist/engine/` never imports from `shortlist/server/`. The engine is a pure library.
2. Read `.claude/rules/plex-safety.md` before touching any code path that writes to Plex
   or plex.tv. Summary: snapshot before restriction writes; share filters are
   read-modify-write merges, never rebuilt; only `shortlist_*`-labeled collections may be
   touched; every write path takes `dry_run`; tokens never in logs or exceptions.
3. Tests are required. No test may touch the network. Use the conftest fixtures,
   recorded fixtures in `tests/fixtures/`, or `tests/fakes/fake_plex.py`. Privacy/merge code
   changes need property tests.
4. Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
5. Docs ship with the feature: update the README and docs in the same PR.

## Branches

Open PRs against `dev`. CI runs on the PR (a docs-only or web-only change skips the suites it can't affect), and
once the PR is out of draft an AI reviews its diff. Merged, it is published as `ghcr.io/stevezau/shortlist:dev`.
`master` is the stable branch and moves only by a `dev` to `master` PR at release time.

If your pull request comes from a fork, expect the `ai-review (dev)` check to fail: fork runs get no secrets. You don't
need to do anything. The owner runs the review by hand (a `@claude review` comment), then passes the check with the
`ai-review-override` label.

## Reporting bugs

Use the issue templates, or the **Have an issue?** page in the app, which opens a pre-filled bug
report with a secrets-free diagnostic. Both open a public issue, so don't use them for a privacy leak (someone saw
a row that wasn't theirs). Report it privately, as [SECURITY.md](SECURITY.md) describes. Privacy bugs are handled
first.
