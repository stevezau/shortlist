# Branching, branch protection and release flow

Moved out of `.claude/CLAUDE.md`. Read before pushing to `master`, cutting a release, or touching branch protection / required CI checks.

- **Branch model**: `dev` is the default/working branch; commit and push here, and every green `dev` push
  publishes `ghcr.io/stevezau/shortlist:dev`. `master` advances only by a `dev` → `master` PR at release time;
  release tags `vX.Y.Z` go on `master` (CI builds `:latest` + `:X.Y.Z` + `:dev`).
- **One full CI run per commit.** The suite runs on the branch run that comes before a `dev` push. A push
  (dev or tag) whose commit already has a green push or `workflow_dispatch` run skips the tests and only
  publishes (`already-green` job in `ci.yml`); a commit that never passed runs everything. A `master` push runs
  nothing, and `dev` → `master` PRs run nothing: `master`'s required checks are read from the PR head commit,
  which is the `dev` tip and already carries them. If a release PR ever shows those checks as "expected"
  instead of passed, run `gh workflow run ci.yml --ref dev` and say so to the owner.
- **Branch protection.** Force-pushes and deletions are blocked on both branches. `master` also
  requires `lint`/`test-python`/`test-web`/`e2e` — which are GATE jobs (`test-python`/`e2e` just
  assert their `*-shard` matrix legs passed), so the shard count can change without touching branch
  protection. Sharding those jobs under their old names is what blocked the v1.7.0 release PR with
  all checks green: the required contexts had been renamed out of existence and nothing noticed,
  because `dev` requires no checks. `dev` has no required checks on purpose — they
  would block the direct pushes that are how you work on it. `enforce_admins` is off on both,
  leaving an override for a genuine emergency.

  Required checks alone do **not** require a pull request, and this file used to claim they did
  ("only advances via a green PR"). They don't: `v1.0.0` was committed straight to `master` on
  2026-08-04 under exactly that config. Commit the release on `dev` and promote it — a commit that
  lands on `master` alone diverges the branches for real, and the next `dev` → `master` PR reverts
  it silently, because `dev` never had it.

  After a release, fast-forward `dev` to `master` (`git push origin master:dev`): the merge commit then
  lives on both branches and GitHub's "ahead/behind" counter reads 0/0. Until then it reads "`master` is N
  commits ahead of `dev`", which is cosmetic (every PR merge mints a merge commit on the base branch). The
  real drift check is content: `git fetch origin && git diff --quiet origin/master origin/dev`.

## Cutting a release

Only the owner decides to release. The checklist, in order:

1. On `dev`: add a dated `## [X.Y.Z]` section to `CHANGELOG.md`. The `release` CI job extracts it for the
   GitHub Release notes and fails the tag build if it is missing.
2. Bump `__version__` in `shortlist/__init__.py` (`pyproject.toml` reads it).
3. Regenerate `web/openapi.snapshot.json` (command in `tests/unit/test_openapi_snapshot.py`) and the two
   generated website files, `python scripts/build_feed.py` and `python scripts/build_llms_full.py`.
4. Run the Architecture Review on the release diff (`git diff origin/master...dev`; a release always gets one)
   BEFORE the release commit's branch run, so its fixes land ahead of the one CI run. Then push `dev`, open the
   `dev` → `master` PR, and merge once its checks show green.
5. Tag `vX.Y.Z` on `master`, and wait for the tag build to finish before pushing anything to `dev`: a push of the
   same SHA shares the tag build's concurrency group and can displace it, so `:latest` never publishes.
6. Fast-forward `dev` to `master`.
