# Branching, branch protection and release flow

Read before pushing to `master`, cutting a release, or touching branch protection or required CI checks.

- **Branch model**: `dev` is the default/working branch; commit and push here, and every green `dev` push
  publishes `ghcr.io/stevezau/shortlist:dev`. `master` advances only by a `dev` → `master` PR at release time;
  release tags `vX.Y.Z` go on `master` (CI builds `:latest` + `:X.Y.Z` + `:dev`).
- **One full CI run per tree.** The suite runs on the branch run that comes before a `dev` push. A release's
  merge commit has dev's tree, so the tag build is the same code that already passed. A push (dev or tag) whose
  tree already has a green push or `workflow_dispatch` run (matched on `head_commit.tree_id`) skips the tests and only
  publishes (`already-green` job in `ci.yml`, which runs `scripts/ci_already_green.sh`); a tree that never passed
  runs everything, and so does any doubt (an API error, a rate limit, unexpected output). A `master` push runs
  nothing, and `dev` → `master` PRs run nothing: `master`'s required checks are read from the PR head commit,
  which is the `dev` tip and already carries them. If a release PR ever shows those checks as "expected"
  instead of passed, run `gh workflow run ci.yml --ref dev` and say so to the owner.
- **Branch protection.** Force-pushes and deletions are blocked on both branches. `master` requires
  `lint`/`test-python`/`test-web`/`e2e`. `test-python` and `e2e` are gate jobs that assert their `*-shard` matrix
  legs passed, so the shard count can change without touching branch protection. Never rename a required
  context: sharding under the old names blocked the v1.7.0 release PR with every check green, because the
  required contexts no longer existed and nothing noticed. `dev` requires no checks, so direct pushes work. Three rulesets
  keep agents from deploying. "Only the owner updates release branches" lets only the repository admin update or
  delete `master`, and "Only the owner creates release tags" does the same for `v*` tags. "Only the owner pushes
  dev directly" requires a pull request (no approvals) for `dev`, with the admin bypassing it for direct pushes.
  A direct push from any other actor, including the Actions token (triage) and the Claude app (`@claude`), is
  rejected with GH013. `dev` used to carry the same "restrict updates" rule as `master`, but that showed
  "Merging is blocked: Cannot update this protected ref" on every pull request into `dev`, with a bypass tick
  per merge. The cost of the swap: a token with write access (the Claude app's) could merge a pull request into
  `dev` through the API, and GitHub no longer rejects that. So CI's `docker` job publishes only when the push's
  actor is the owner, and `owner-pushes-only` fails the run for anyone else's push to `dev` or a tag. A release PR into `master` still needs the bypass tick. CI's `gh release create` publishes to a tag that already exists, so the tag
  ruleset doesn't block it.
  `enforce_admins` is off on both for emergencies.

  Required checks do not require a pull request. Commit the release on `dev` and promote it. A commit that
  lands on `master` alone diverges the branches, and the next `dev` → `master` PR reverts it silently.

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
4. Run `safety-review` on Opus on the release diff (`git diff origin/master...dev`; a release always gets one)
   BEFORE the release commit's branch run, so its fixes land ahead of the one CI run. Then push `dev`, open the
   `dev` → `master` PR, and merge once its checks show green.
5. Tag `vX.Y.Z` on `master`, and wait for the tag build to finish before pushing anything to `dev`: a push of the
   same SHA shares the tag build's concurrency group and can displace it, so `:latest` never publishes.
6. Fast-forward `dev` to `master`.
