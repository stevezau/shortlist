---
paths:
  - "shortlist/**"
  - "web/src/**"
  - "docs/**"
  - "CHANGELOG.md"
  - "Dockerfile"
  - "pyproject.toml"
---

# Documentation Updates

Wording is in `.claude/rules/writing.md`. Behaviour, config, env var and API changes ship their docs in the same
change. Put the fact on the one page that owns it:

- `README.md`: features, install, config examples
- `docs/reference/`: `api.md`, `settings.md`, `environment.md`
- `docs/guides/`: one page per task; `docs/guides.md` is the index
- A breaking change also needs before/after examples and migration steps.

After any `docs/` change, run `python scripts/build_llms_full.py` and commit `docs/llms-full.txt`.

After a release (a new dated heading in `CHANGELOG.md`), set `stable_version` and `stable_released` in
`docs/_config.yml`, run `python scripts/build_feed.py`, and commit both.

Never commit hostnames, IPs or personal paths (`CLAUDE.local.md`).
