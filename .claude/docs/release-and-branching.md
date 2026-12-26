# Branching, branch protection and release flow

Read before pushing to `master`, cutting a release, or touching branch protection or required CI checks.

- **Branch model**: `dev` is the default branch; it moves only when the owner merges a pull request, and every
  green `dev` push publishes `ghcr.io/stevezau/shortlist:dev`. `master` advances only by a `dev` → `master` PR at release time;
  release tags `vX.Y.Z` go on `master` (CI builds `:latest` + `:X.Y.Z`).
- **When the suite runs.** A pull request's run is its one full run before the merge. A release's merge commit has
  dev's tree, so the tag build is the same code that already passed. A push (dev or tag) whose tree already has a
  green push or `workflow_dispatch` run (matched on `head_commit.tree_id`) skips the tests and only publishes
  (`already-green` job in `ci.yml`, which runs `scripts/ci_already_green.sh`). Every other push runs everything and
  then publishes, including the `dev` push after a merge (`pull_request` runs don't count), and so does any doubt
  (an API error, a rate limit, unexpected output). A `master` push runs
  nothing, and a `dev` → `master` PR runs only `ai-review (master)` (any other branch into `master` gets the same
  reviewers as a PR into `dev`): `master`'s other required checks are read from
  the PR head commit, which is the `dev` tip and already carries them. The PR branch is normally the `dev` tip
  itself, so its tree has a green `dev` push run. If a release PR ever shows those checks as "expected"
  instead of passed, run `gh workflow run ci.yml --ref dev` and say so to the owner.
- **Branch protection.** Force-pushes and deletions are blocked on both branches. `dev` requires
  `lint`/`test-python`/`test-web`/`e2e`, and `ai-review (dev)` once the owner adds it after its first green run;
  `master` requires the same four and `ai-review (master)` once a release PR has run it green. Both go through a
  pull request, with no bypass actor. `test-python` and `e2e` are gate jobs that assert
  their `*-shard` matrix legs passed, so the shard count can change without touching branch protection. Never
  rename a required context: sharding under the old names blocked the v1.7.0 release PR with every check green,
  because the required contexts no longer existed and nothing noticed. Add `ai-review (dev)` to the `dev` ruleset
  only after its first green run on a real pull request, and `ai-review (master)` to the `master` ruleset only
  after a release PR carrying `scripts/ai_review.py` has run it green (`master` has no script until then). The
  job is named for its base branch, so a result for one can't satisfy the other.
  Two more rulesets keep agents from deploying. "Only the owner updates release branches" lets only the
  repository admin update or delete `master` (a release PR needs the bypass tick, and the checks of the no-bypass
  `master` ruleset still bind it), and "Only the owner creates release tags" does the same for `v*` tags. Nobody
  pushes `dev` directly, the owner included: a pull request is the only way in, so an agent holding a write token
  can't deploy by pushing. CI's `docker` job still publishes only when the push's actor is the owner, which is who
  merges, and `owner-pushes-only` fails the run for anyone else's push to `dev` or a tag. CI's `gh release create`
  publishes to a tag that already exists, so the tag ruleset doesn't block it. The one exception is the release
  tag: an agent pushes it over SSH with the owner's key, so the tag ruleset and `owner-pushes-only` both see the
  owner. That key is all that stands between an agent and a `:latest` deploy.

  `ai-review (dev)` (`.github/workflows/ai-review.yml`) runs every reviewer the changed paths need on a `dev` PR's final
  diff and fails on a HIGH finding. On a `dev` → `master` PR it runs one architecture review of the whole release
  and fails on a HIGH. Each reviewer also lists the files it did not read; a `dev` PR fails when one of them is under
  `shortlist/`, `web/src/`, `.github/` or `scripts/`, and a release only shows them. The owner passes one `dev` or `master` push with the `ai-review-override` label, added after that push,
  then "Re-run failed jobs". It can't stop an agent that holds the owner's GitHub login from adding the
  label (release pull requests included) or merging; the guard hook and deny rules block only the usual forms.
  Retargeting a pull request's base starts no run: close and reopen it. The Dependabot pip lock commit
  (`dependabot-lock.yml`, pushed with `GITHUB_TOKEN`) starts no `pull_request` run either, so `ai-review (dev)` has no
  result on that head; the owner closes and reopens the PR to run it. Dependabot runs see only Dependabot
  secrets, so the owner adds `CLAUDE_CODE_OAUTH_TOKEN` there too, or reads the change and adds the override label.
  A Dependabot PR that touches only dependency files passes without a review. Draft PRs are skipped until they leave
  draft. A fork PR that needs a reviewer fails, because fork runs get no secrets: the owner comments `@claude review`
  (`claude.yml` posts a read-only review), reads it, adds the label and re-runs the job.
  A pull request that changes the files defining the review or instructing agents (`.github/workflows/`,
  `.github/issue-bot/`, `.github/copilot-instructions.md`, `.github/instructions/`, `.claude/` except `.claude/docs/`,
  `.agents/`, `.mcp.json`, `.pre-commit-config.yaml`,
  `scripts/ai_review.py`, and `AGENTS.md`, `CLAUDE.md` or `GEMINI.md` in any folder; the list is
  `REVIEW_PATHS`) fails `ai-review (dev)` until the owner reads them and adds the override label. That stops a change
  to the review or to what later sessions load
  from merging on the old review's say-so. It can't stop a hostile one: GitHub runs a pull request's own copy of its
  workflows, so a PR can replace `ai-review.yml` with a job that passes. The owner reads every workflow change.

  Commit the release to `dev` through a pull request and promote it. A commit that
  lands on `master` alone diverges the branches, and the next `dev` → `master` PR reverts it silently.

  After a release, GitHub's "ahead/behind" counter reads "`master` is N commits ahead of `dev`". That is
  cosmetic (every PR merge mints a merge commit on the base branch), and nobody can fast-forward `dev` by push.
  The real drift check is content: `git fetch origin && git diff --quiet origin/master origin/dev`.

## Cutting a release

Only the owner decides to release. The checklist, in order:

1. On `dev`: add a dated `## [X.Y.Z]` section to `CHANGELOG.md`. The `release` CI job extracts it for the
   GitHub Release notes. A missing or blank section fails the tag build before it publishes anything
   (`scripts/release_notes.py`).
2. Bump `__version__` in `shortlist/__init__.py` (`pyproject.toml` reads it; the tag build fails if the tag differs).
3. Regenerate `web/openapi.snapshot.json` (command in `tests/unit/server/test_openapi_snapshot.py`), set `stable_version`
   and `stable_released` in `docs/_config.yml`, and regenerate the two generated website files,
   `python scripts/build_feed.py` and `python scripts/build_llms_full.py`.
4. Run `safety-review` on Opus on the release diff (`git diff origin/master...dev`; a release always gets one)
   BEFORE the release commit's branch run, so its fixes land ahead of the one CI run. Merge the release commit into
   `dev` by pull request; an agent opens the `dev` → `master` PR, and the owner merges it once its checks show green.
5. Tag `vX.Y.Z` on `master`. An agent does this once the owner has merged the release PR, pushing over SSH with
   the owner's key, which passes the tag ruleset.
