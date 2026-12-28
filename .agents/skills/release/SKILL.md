---
name: release
description: Use when preparing a release, writing the CHANGELOG section for a version, or drafting the dev to master pull request. The owner merges into `master`; an agent opens the PRs and pushes the tag.
---

# Cut a release

Read `.claude/docs/release-and-branching.md` first. Only the owner decides to release. Agents prepare, commit only
when asked, open the PRs and push the tag. Merge into `dev` only when the owner asks; the owner merges into
`master`. Never push either.

## Agent steps

1. `git fetch origin`; work from the `dev` tip. `git diff origin/master origin/dev` shows what ships.
2. In `CHANGELOG.md`, move `## [Unreleased]` content into `## [X.Y.Z] - YYYY-MM-DD` and leave an empty
   `## [Unreleased]`. Write for the person running the server (`.claude/rules/writing.md`).
3. Set `__version__` in `shortlist/__init__.py`, and `stable_version` and `stable_released` in `docs/_config.yml`.
4. Regenerate `web/openapi.snapshot.json` (command in `tests/unit/server/test_openapi_snapshot.py`), then
   `python scripts/build_feed.py` and `python scripts/build_llms_full.py`.
5. `python scripts/check_prose.py` and `ruff check . && ruff format --check .`.
6. Run `safety-review` with `model: opus` on `git diff origin/master...dev`, before the branch CI run. Fix HIGH
   first.
7. Show the owner the diff and the PR text in a fenced block (title `release: vX.Y.Z`, body from the CHANGELOG
   section, no tables, no hard wraps). Once they agree, commit on a branch and open the PR into `dev`.
8. After owner step 1 and a green `dev` run: `gh pr create --base master --head dev`, same title and body.
9. After owner step 2: `git fetch origin && git diff --quiet origin/master origin/dev`. If the trees differ, stop.
   Otherwise `git tag -a vX.Y.Z -m vX.Y.Z origin/master && git push origin vX.Y.Z` over SSH. Watch the tag build,
   then verify.

## Owner steps

1. Merge the release PR into `dev`.
2. Merge the `dev` to `master` PR with the bypass tick. If checks show as expected and not passed, run
   `gh workflow run ci.yml --ref dev`.

## Verify

- `gh run list --workflow ci.yml --branch vX.Y.Z --limit 1` is green.
- `gh release view vX.Y.Z` shows the notes.
- `docker buildx imagetools inspect ghcr.io/stevezau/shortlist:X.Y.Z` and `:latest` show the same digest.
- Never deploy or touch the production container. Watchtower recreates it.
