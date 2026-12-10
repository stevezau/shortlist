# How this repo works with AI agents

Shortlist is built with a small team of Claude Code agents. Everything they use lives in the repo, so anyone who
clones it gets the same team. The rules every agent follows are in [AGENTS.md](../AGENTS.md); this page is the map.
For how the app itself works, see [ARCHITECTURE.md](../ARCHITECTURE.md).

## From issue to pull request

```
issue ─► scout (facts) ─► planner (plan) ─► owner approves ─► implementer (tests first, then code)
      ─► verifier (tests, lint) ─► reviewers in parallel ─► fixes ─► draft PR ─► owner merges
```

The main session runs these steps by following [deliver-issue](../.agents/skills/deliver-issue/SKILL.md). A person
approves the plan before any code, and reads and merges every PR. Agents never merge a PR, never push `dev`, `main`
or `master`, and never touch a real Plex server. "Merge" in chat means "ready for me to merge".

## The team

| Agent | Model | Job |
|---|---|---|
| [scout](agents/scout.md) | Haiku | Finds facts in the code, with `file:line`. No opinions. |
| [planner](agents/planner.md) | Opus | Turns an issue into a plan an implementer can follow without asking. |
| [implementer](agents/implementer.md) | Sonnet | Writes the tests first, then the code. |
| [verifier](agents/verifier.md) | Haiku | Runs tests, linters and builds. Reports pass or fail. |
| [code-review](agents/code-review.md) | Sonnet | Simplest code, reuse, fits the architecture, no one-offs, tests with teeth. |
| [safety-review](agents/safety-review.md) | Sonnet; Opus for risky changes | Privacy, Plex writes, identity, migrations, races. |
| [docs-review](agents/docs-review.md) | Haiku | Are the user-facing words right? |
| [architecture-review](agents/architecture-review.md) | Sonnet | Large or cross-module diffs: structure, duplication, dead fallbacks, coupling. |

Each agent uses the cheapest model that does its job well.

## What's in this folder

- `agents/`: the team above. Each file states the agent's goal, input, output and when it is done.
- `rules/`: conventions per area (Python, tests, web, Plex safety, writing). Each loads when an agent opens a
  file it covers.
- `hooks/`: scripts that enforce rules instead of asking. See below.
- `skills/`: links to [`.agents/skills/`](../.agents/skills/), step-by-step procedures shared with other AI tools
  (`deliver-issue`, `review-pr`, `privacy-change`, `release`, `write-migration`, `scoped-tests`).
- `docs/`: design records for features and the [AI plan](docs/plans/ai-modernisation-plan.md).
- `settings.json`: wires up the hooks. `CLAUDE.md`: loads AGENTS.md into Claude Code.

`shortlist/engine/` and `web/` have their own `AGENTS.md` for what is only true there.

## What's enforced, not just asked

- After every edit to a Python file, ruff formats and lints it.
- An edit to a migration that has already shipped is refused.
- Only one test run at a time on a machine.
- A session can't finish while the Python it changed fails ruff or its tests.
- A session that changed the branch (an edit inside this checkout and outside its other worktrees, a `git commit` or an implementer dispatch there) can't finish until its reviewers have run: code-review for every path but prose,
  safety-review for the engine or server, docs-review when Markdown outside `.claude/` and `.agents/`, except AGENTS.md and CLAUDE.md files, or `web/src/`, changes, architecture-review for about 500
  changed lines outside tests, docs and generated files, or three modules. `@claude` on GitHub has the same gate. Which reviewer a diff needs is in
  `hooks/review_paths.py`.
- A Bash command or MCP call that merges or approves a PR, adds the override label (in any letter case), calls the GitHub API, pushes `dev`, `main` or
  `master`, force-pushes, deletes a remote branch other than an `agent/` one, or deletes a repository over MCP is refused, including a push continued over lines, split by empty quotes or run after `cd` without a named branch (`hooks/no_merge_guard.py`; a guard against the usual forms, not a security boundary).
  `no_merge_guard.py` is a tripwire for honest mistakes, not a security boundary. Fix a common phrasing it misses or
  a false positive; don't extend it to chase deliberate bypasses; the GitHub rulesets are the boundary.
- CI's `ai-review (dev)` runs the same reviewers on every PR's final diff, and a PR merges into `dev` only with no HIGH
  finding open. A PR that changes the review's own files or agent instructions (workflows, `.claude/` except `docs/`, `.agents/`, `ARCHITECTURE.md`, `scripts/ai_review.py`, any `AGENTS.md` or `CLAUDE.md`)
  fails it until the owner reads them. The owner's `ai-review-override` label, added after the last push, passes one `dev` or `master` push; the owner's login, and so an agent using it, can add the label, release pull requests included.
  Draft PRs are skipped until they leave draft. CI runs `safety-review` on Opus when a path matches `OPUS_SAFETY_PATHS` in `hooks/review_paths.py`. A Dependabot PR that touches only dependency files passes without a review, since Dependabot runs get no token.
- CI checks the workflows (zizmor, actionlint, and a test of the rules for any job that runs Claude),
  type-checks the engine and runs CodeQL. Only the owner's push publishes an image.

## On GitHub

- **New issues:** a bot labels each one, links likely duplicates, and posts a short first reply: where a bug
  likely is, whether a feature already exists, or which details are missing. Its AI has no tools, sees only the
  issue and public code, and every reply passes a strict filter before it is posted
  ([triage.yml](../.github/workflows/triage.yml)). It writes as `stevezau-bot`, the owner's GitHub App, which
  has Issues access and nothing else; each run gets a one-hour token for this repo only.
- **Who's waiting:** `needs reply` means someone is waiting on the owner; `waiting response` means the bot asked
  the author for details. Unanswered requests close after three weeks.
- **`@claude`:** the owner can comment `@claude` on any issue or PR to plan or build it on a fresh runner.
  A run is read-only unless the comment starts with `go`. Nobody else's comment starts it ([claude.yml](../.github/workflows/claude.yml)).

### What keeps the bots safe

- The issue bot's AI has no tools. Code fetches what it reads and checks what it writes: known labels only,
  links only to this repo and its docs, no mentions, commands or hidden characters. The tests in
  `tests/unit/test_issue_bot.py` hold one case per attack tried.
- `@claude` answers only the owner, can't push `dev`, `master` or tags (a PR is the only way into `dev`), can't edit `.claude/`, and has secrets
  scrubbed from what it runs.
- Every bot job can reach only GitHub, Anthropic and the package registries it needs.
- Still open: plain-English misdirection in a reply (every reply says it's an automatic first look), and a
  hijacked `@claude`, or an agent holding the owner's GitHub login, could still merge a PR or add the override
  label. CI then refuses to publish an image for anyone but the owner's push and its `owner-pushes-only` job
  fails as the alarm, but the commit stays until the owner reverts it.

Contributing with your own AI tools? See [AI_POLICY.md](../AI_POLICY.md).
