# Engine

Rules for `shortlist/engine/` that the root `AGENTS.md` does not cover.

## Purity

- Nothing here imports `shortlist.server`. Entry points take config dataclasses (`request_config.py`,
  `models.py`) and client instances, and return report objects. No DB, no FastAPI, no settings store.
- Anything the engine needs from the server arrives as an argument or a store protocol. If you want to import
  server code, pass the thing in instead.

## Clients

- `clients/` holds every external system: `plex_pms.py`, `plextv.py`, `tmdb.py`, `tautulli.py`, `seerr.py`,
  `arr.py`, `mdblist.py`, `trakt.py`, `search.py`, `poster.py`. Retry lives in `clients/http_retry.py`.
- Tests never touch the network. `tests/conftest.py` has the fixtures `mock_plex`, `mock_plextv`, `mock_tmdb`
  and `mock_curator`, and `tests/fakes/fake_plex.py` is a stub PMS plus plex.tv for flows.
- A new assumption about a PMS or plex.tv response shape needs a recorded fixture in `tests/fixtures/`
  (`tests/fixtures/README.md` says how).

## Privacy and writes

- Write ordering, share-filter merging and ownership live in `pipeline.py`, `privacy.py` and `delivery.py`.
  Read `.claude/rules/plex-safety.md` before editing any of them, and use the `privacy-change` skill.
- Every write path takes `dry_run`. Check that a new one does.

## Types

- CI runs `basedpyright` on `shortlist/engine` only (`[tool.basedpyright]` in `pyproject.toml`, the `lint` job in
  `.github/workflows/ci.yml`). `.basedpyright/baseline.json` holds the errors that existed when it was added.
- A new type error fails CI. Fix it. Run `basedpyright --writebaseline` only after fixing errors, never to hide
  a new one.

## Eval tools

- `eval/replay.py` and `scripts/replay_eval.py` replay held-out watches against the AI search (issue #152).
  They spend real money unless the AI is local. Run them only on a COPY of the config, and ask first.
- `scripts/recency_eval.py` and `scripts/recheck_pms_assumptions.py` are maintenance tools. CI does not run them
  and the image does not ship them.
