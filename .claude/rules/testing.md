---
paths:
  - "tests/**/*.py"
---

# Testing Conventions

- Split a big module's tests into `test_{module}_{topic}.py`, with shared helpers in a `*_support.py` beside them.
- Test names are a sentence naming the behaviour.
- Nothing touches the network: Plex, plex.tv, Tautulli, TMDB and LLMs are mocked (fixtures in `tests/conftest.py`)
  or faked (`tests/fakes/fake_plex.py` for full-stack flows).
- Prefer replaying a recorded response from `tests/fixtures/` over a hand-built mock return value.
- **The fake must be no easier than the real server.** Where a fixture records a real response shape, the fake
  matches it. A fake that listed labels inline, as a real PMS does not, hid a broken production path.
- Filter parse, merge and serialize code gets hypothesis property tests: the round trip must hold.

## Asserting boundary calls

Assert the arguments the code controls, not only that the call happened. If removing a parameter from the code
under test wouldn't break the test, the test doesn't cover it.

## Cover the matrix, not one cell

When a function branches on the type or state of an input, test every cell that behaves differently. Where two
collapse, say why in one line. The recurring ones:

- `user_type`: shared, managed, owner
- watch-history token: owner (admin token), shared (own roster token), managed (roster miss, switch-exchanged
  token), all in `ShareTokenWatchSource` (`TestShareTokenWatchSource`)
- curator provider: anthropic, openai, openai_compatible (Ollama and other local servers), google, none
- filter state: empty, shortlist-only, the owner's own filters, mixed

## Scratch space and database cleanup

- Don't pass `--basetemp`. For another disk-backed parent, set `PYTEST_DEBUG_TEMPROOT`. Never reuse or delete
  another run's scratch.
- Wrap engine setup and fixture `yield` in `tests.db_helpers.disposing_engine`, each property-test example
  included. SQLite's connection context manager doesn't close, so add `contextlib.closing`.
