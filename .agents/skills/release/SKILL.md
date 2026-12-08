---
name: release
description: Use when preparing a release, writing the CHANGELOG section for a version, or drafting the dev to master pull request. The owner does every push, merge and tag.
---

# Cut a release

The rules and the reasons are in `.claude/docs/release-and-branching.md`. Read it first. This is the checklist
split by who does what.

## Who does what

- Agents prepare: the CHANGELOG section, the version bump, generated files, checks, the `safety-review` and
  the PR text. They commit only when asked.
- The owner does every push to `dev` or `master`, the PR merge, the `v*` tag and the bypass tick. Agents never
  push `dev` or `master` and never create tags. Rulesets reject them anyway.
- Only the owner decides to release.

## Agent steps

1. `git fetch origin`. Work from the `dev` tip. Check `git diff --quiet origin/master origin/dev` to see what
   the release carries.
2. In `CHANGELOG.md`, rename `## [Unreleased]` content into a new `## [X.Y.Z] - YYYY-MM-DD` section above the
   last release, and leave an empty `## [Unreleased]`. Groups are `### Added`, `### Changed`, `### Fixed`.
   Write for the person running the server: what changed and what they do about it
   (`.claude/rules/writing.md`). The tag build fails if the section is missing.
3. Set `__version__` in `shortlist/__init__.py`. `pyproject.toml` reads it.
4. Regenerate the derived files: `web/openapi.snapshot.json` (command in
   `tests/unit/test_openapi_snapshot.py`), `python scripts/build_feed.py`, `python scripts/build_llms_full.py`.
5. Run `python scripts/check_prose.py` and `ruff check . && ruff format --check .`.
6. Run `safety-review` with `model: opus` on `git diff origin/master...dev`. A release always gets one, before the branch
   CI run, so its fixes land ahead of the one CI run. Fix HIGH findings first.
7. Hand the owner: the diff to commit, and the PR text in a fenced code block (title `release: vX.Y.Z`, body from
   the CHANGELOG section, no tables, no hard-wrapped prose).

## Owner steps

1. Push `dev` and wait for its CI run to go green.
2. Open the `dev` to `master` PR. Its checks come from the `dev` tip. If they show as expected, not passed, run
   `gh workflow run ci.yml --ref dev`. The PR also needs `ai-review`, which runs `architecture-review` on release
   PRs. It fails while the PR changes the review gate itself (see the header of `ai-review.yml`); read those files
   and add `ai-review-override`.
3. Merge in the GitHub UI with the bypass tick. `master` allows only the admin to update it. The merge creates a
   merge commit on `master`, so `master` holds `dev` but is not the same commit until step 5.
4. Tag `vX.Y.Z` on `master`. Wait for the tag build to finish before pushing anything to `dev`: the same SHA
   shares its concurrency group and can displace it, so `:latest` never publishes.
5. `git push origin master:dev`, so the merge commit is on both branches.

## What CI publishes

- A `v*` tag publishes `ghcr.io/stevezau/shortlist` as `:latest` (not for a hyphenated pre-release tag),
  `:X.Y.Z` and `:dev`. The `release` job creates the GitHub Release from the CHANGELOG section.
- A tree that already passed CI skips the tests and only publishes. A `master` push publishes nothing.

## Verify

- `gh run list --workflow ci.yml --branch vX.Y.Z --limit 1` shows the tag build green.
- `gh release view vX.Y.Z` shows the notes.
- `docker buildx imagetools inspect ghcr.io/stevezau/shortlist:X.Y.Z` and `:latest` show the same digest.
- Never run a deploy or touch the production container. Watchtower recreates it.
