---
name: release
description: Use when preparing a release, writing the CHANGELOG section for a version, or drafting the dev to master pull request. The owner merges; an agent opens the PRs and pushes the tag.
---

# Cut a release

The rules and the reasons are in `.claude/docs/release-and-branching.md`. Read it first. This is the checklist
split by who does what.

## Who does what

- Agents prepare: the CHANGELOG section, the version bump, generated files, checks, the `safety-review` and
  the PR text. They commit only when asked, open the `dev` to `master` PR, and push the `v*` tag after the owner
  merges it.
- The owner does every PR merge and the bypass tick. Agents never merge and never push `dev` or `master`.
- Only the owner decides to release.

## Agent steps

1. `git fetch origin`. Work from the `dev` tip. Check `git diff --quiet origin/master origin/dev` to see what
   the release carries.
2. In `CHANGELOG.md`, rename `## [Unreleased]` content into a new `## [X.Y.Z] - YYYY-MM-DD` section above the
   last release, and leave an empty `## [Unreleased]`. Groups are `### Added`, `### Changed`, `### Fixed`.
   Write for the person running the server: what changed and what they do about it
   (`.claude/rules/writing.md`). Without it the tag build fails before it publishes anything.
3. Set `__version__` in `shortlist/__init__.py`. `pyproject.toml` reads it, and the tag build fails if the tag
   differs from it. Set `stable_version` and `stable_released` in `docs/_config.yml` to the same release.
4. Regenerate the derived files: `web/openapi.snapshot.json` (command in
   `tests/unit/server/test_openapi_snapshot.py`), `python scripts/build_feed.py`, `python scripts/build_llms_full.py`.
5. Run `python scripts/check_prose.py` and `ruff check . && ruff format --check .`.
6. Run `safety-review` with `model: opus` on `git diff origin/master...dev`. A release always gets one, before the branch
   CI run, so its fixes land ahead of the one CI run. Fix HIGH findings first.
7. Hand the owner: the diff to commit, and the PR text in a fenced code block (title `release: vX.Y.Z`, body from
   the CHANGELOG section, no tables, no hard-wrapped prose).
8. After owner step 1, once the release commit's `dev` CI run is green, open the `dev` to `master` PR:
   `gh pr create --base master --head dev`, with the same title and body.
9. After owner step 2, run `git fetch origin && git diff --quiet origin/master origin/dev`. If the trees differ,
   stop and tell the owner. Otherwise tag the `master` tip and push it over SSH:
   `git tag -a vX.Y.Z -m vX.Y.Z origin/master && git push origin vX.Y.Z`. The owner's key passes the tag ruleset.
   Watch the tag build to the end, then run the checks under Verify.

## Owner steps

1. Merge the release commit into `dev` by pull request and wait for its CI run to go green.
2. Merge the `dev` to `master` PR with the bypass tick. `master` allows only the admin to update it. Its checks come
   from the `dev` tip, plus `ai-review (master)`. If the others show as expected, not passed, run
   `gh workflow run ci.yml --ref dev`.

## What CI publishes

- A `v*` tag publishes `ghcr.io/stevezau/shortlist` as `:latest` (not for a hyphenated pre-release tag) and
  `:X.Y.Z`. The `release` job creates the GitHub Release from the CHANGELOG section.
- Only a `dev` push publishes `:dev`, and only while its commit is still `dev`'s tip.
- A tree that already passed CI skips the tests and only publishes. A `master` push publishes nothing.

## Verify

- `gh run list --workflow ci.yml --branch vX.Y.Z --limit 1` shows the tag build green.
- `gh release view vX.Y.Z` shows the notes.
- `docker buildx imagetools inspect ghcr.io/stevezau/shortlist:X.Y.Z` and `:latest` show the same digest.
- Never run a deploy or touch the production container. Watchtower recreates it.
