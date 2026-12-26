---
paths:
  - "shortlist/**"
  - "web/src/**"
  - "Dockerfile"
  - "pyproject.toml"
---

# Documentation Updates

How to write it: `.claude/rules/writing.md`. A doc update adds the new fact on the page that owns it; it does not
re-explain the feature on every page that mentions it.

When modifying code, check if documentation needs updating.

## Trigger Conditions

Update docs when: new features are added, APIs change, breaking changes occur,
dependencies/requirements change, config options or env vars are modified, or code examples become
outdated.

## What to Update

- **README.md**: Features list, installation steps, config examples
- **docs/reference/**: `api.md` for endpoint signatures and request/response examples, `settings.md` and
  `environment.md` for config options, env vars and defaults
- **docs/guides/**: one page per task (`troubleshooting.md`, `schedules.md`, …); `docs/guides.md` is their index
- **Code examples**: Verify snippets still work after signature changes; update imports

## After any docs/ change

Regenerate the agent-facing corpus and commit it with the same change:

```bash
python scripts/build_llms_full.py
```

`docs/llms-full.txt` is every page's text in one file, for AI agents that would otherwise crawl
every page. GitHub Pages runs only its allow-listed plugins, so nothing builds it at deploy time — it is
committed, and `tests/unit/repo/test_llms_full.py` fails if it drifts from `docs/`.

## After a release (any CHANGELOG.md change that adds a dated version heading)

Set `stable_version` and `stable_released` in `docs/_config.yml` to the new release, then regenerate the website's
release feed, and commit both with the release:

```bash
python scripts/build_feed.py
```

`docs/feed.xml` is an Atom feed of the newest 20 releases, built from CHANGELOG.md for the same reason
as llms-full: nothing on GitHub Pages can build it. `tests/unit/repo/test_feed.py` fails if it drifts.

## After a website change has deployed

Tell Bing and the other IndexNow engines the pages changed (no account needed; the key file is
`docs/<key>.txt`):

```bash
python scripts/indexnow_ping.py
```

## Breaking Changes

Document what changed, provide before/after examples, and include migration steps (+ Alembic
migration for schema changes).

## Never

Never let environment-specific details from CLAUDE.local.md (hostnames, IPs, personal paths) leak
into committed docs — the public repo stays environment-agnostic.
