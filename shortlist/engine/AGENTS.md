# Engine

What the root `AGENTS.md` does not say about `shortlist/engine/`.

- No DB, FastAPI or settings store here. Anything the engine needs from the server arrives as an argument or a store
  protocol.
- Write ordering, share-filter merging and ownership live in `pipeline.py`, `rows/delivery.py`, `plex/privacy.py`
  and `plex/delivery.py`. Read `.claude/rules/plex-safety.md` and use the `privacy-change` skill before editing them.
- A new assumption about a PMS or plex.tv response shape needs a recorded fixture (`tests/fixtures/README.md`).
- CI type-checks this folder against `.basedpyright/baseline.json`. Fix a new error. Run
  `basedpyright --writebaseline` only after fixing errors, never to hide one.
