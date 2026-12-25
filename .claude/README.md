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
- `docs/`: the Plex safety evidence, how jobs and runs work, and the release process.
- `settings.json`: wires up the hooks. `CLAUDE.md`: loads AGENTS.md into Claude Code.

`shortlist/engine/` and `web/` have their own `AGENTS.md` for what is only true there.

## What's enforced, not just asked

- After every edit to a Python file, ruff formats and lints it.
- An edit to a migration that has already shipped is refused.
- Only one test run at a time on a machine.
- A session can't finish while the Python it changed fails ruff or its tests.
- A command or MCP call that merges or approves a PR, adds the override label, calls the GitHub API, pushes
  `dev`, `master` or `main`, force-pushes, or deletes a tag or repository is refused. The exact forms are in
  [no_merge_guard.py](hooks/no_merge_guard.py). It catches honest mistakes; the GitHub rulesets are the security
  boundary. Fix a common phrasing it misses or a false positive, and don't extend it to chase deliberate bypasses.
- CI's `ai-review (dev)` runs the reviewers a diff needs, and a PR merges into `dev` only with no confirmed HIGH
  finding open. Which reviewers, and when `safety-review` runs on Opus, is in
  [review_paths.py](hooks/review_paths.py) (`python3 .claude/hooks/review_paths.py` lists them). The override
  label, forks, Dependabot and changes to the review's own files are in
  [release-and-branching.md](docs/release-and-branching.md).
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
  A run is read-only unless `@claude` is followed by `go`, alone or with punctuation (`@claude go, answers: 1 yes`).
  Nobody else's comment starts it ([claude.yml](../.github/workflows/claude.yml)).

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
