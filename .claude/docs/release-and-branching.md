# Branching, branch protection and release flow

The release checklist is the [release skill](../../.agents/skills/release/SKILL.md).

- `dev` is the default branch; every green `dev` push publishes `ghcr.io/stevezau/shortlist:dev`. `master` moves
  only by a `dev` → `master` PR at release time; `vX.Y.Z` tags on it publish `:latest` and `:X.Y.Z`.
- Commit the release to `dev` and promote it. A commit landing on `master` alone is silently reverted by the next
  `dev` → `master` PR.
- A push whose tree already has a green push or `workflow_dispatch` run only publishes. A `dev` → `master` PR runs
  only `ai-review (master)`: its other required checks come from the `dev` tip commit.
- "`master` is N commits ahead of `dev`" after a release is cosmetic. Check content:
  `git diff --quiet origin/master origin/dev`.

## Branch protection

- `dev` requires `lint`, `test-python`, `test-web`, `e2e` and `ai-review (dev)`; `master` the same four and
  `ai-review (master)`. No bypass actor on those, no force-push or deletion.
- Never rename a required check: the old name never reports again and the PR blocks with every check green. That
  is why `test-python`, `test-web` and `e2e` are gate jobs over their shards.
- Add a check to a ruleset only after it has run green once on that branch.
- Two more rulesets let only the repository admin update `master` or create `v*` tags. `dev` takes pull requests
  only, the owner's included. CI publishes only the owner's pushes, and `owner-pushes-only` fails on anyone else's.
- The exception is the release tag: an agent pushes it over SSH with the owner's key. That key is all that stands
  between an agent and a `:latest` deploy.

## ai-review

- A HIGH from any reviewer blocks. Only code-review and safety-review also block by not finishing: they get two more
  passes over the app files they left unread. docs-review and architecture-review show what they missed.
- The owner passes one `dev` or `master` push with the `ai-review-override` label: add it after that push, then
  "Re-run failed jobs".
- Fork PRs get no secrets: the owner comments `@claude review`, reads it, adds the label and re-runs.
- A PR changing the review or agent instructions (`REVIEW_PATHS` in `scripts/ai_review.py`) always fails until the
  owner reads it and adds the label. GitHub runs a PR's own copy of the workflows, so the owner reads every
  workflow change. New `OPUS_SAFETY_PATHS` entries in `.claude/hooks/review_paths.py` are the exception: they only
  make reviews stricter, and the job runs the base branch's copy, so such a PR is reviewed like any other.
- Retargeting a PR's base, or the Dependabot lock commit, starts no run: close and reopen.
- Dependabot runs see only Dependabot secrets: add `CLAUDE_CODE_OAUTH_TOKEN` there too, or read and label.
