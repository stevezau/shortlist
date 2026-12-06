# How this repo works with AI agents

Shortlist is built with a small team of Claude Code agents. Everything they use lives in the repo, so anyone who
clones it gets the same team. The rules every agent follows are in [AGENTS.md](../AGENTS.md); this page is the map.
For how the app itself works, see [ARCHITECTURE.md](../ARCHITECTURE.md).

## From issue to pull request

```
issue ─► scout (facts) ─► planner (plan) ─► owner approves ─► implementer (tests first, then code)
      ─► verifier (tests, lint) ─► reviewers in parallel ─► fixes ─► simplifier ─► draft PR ─► owner merges
```

The main session runs these steps by following [deliver-issue](../.agents/skills/deliver-issue/SKILL.md). A person
approves the plan before any code, and reads and merges every PR. Agents never merge, never push `dev` or
`master`, and never touch a real Plex server.

## The team

| Agent | Model | Job |
|---|---|---|
| [scout](agents/scout.md) | Haiku | Finds facts in the code, with `file:line`. No opinions. |
| [planner](agents/planner.md) | Opus | Turns an issue into a plan an implementer can follow without asking. |
| [implementer](agents/implementer.md) | Sonnet | Writes the tests first, then the code. |
| [verifier](agents/verifier.md) | Haiku | Runs tests, linters and builds. Reports pass or fail. |
| [privacy-lens](agents/privacy-lens.md) | Sonnet | Can anyone's row or data reach someone else? |
| [test-lens](agents/test-lens.md) | Haiku | Would the tests fail if the change were wrong? |
| [docs-lens](agents/docs-lens.md) | Haiku | Are the user-facing words right? |
| [architecture-review](agents/architecture-review.md) | Opus | Deep review, only for risky changes (Plex writes, migrations, auth). |
| [simplifier](agents/simplifier.md) | Sonnet | Removes what a passing change doesn't need. |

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
- On GitHub, `@claude` can't finish a change until its reviewers have run: test-lens for code, privacy-lens
  for the engine or server, docs-lens for docs and user text.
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
- **`@claude`:** the owner can comment `@claude` on any issue or PR to plan, build or fix it on a fresh runner.
  Nobody else's comment starts it ([claude.yml](../.github/workflows/claude.yml)).

### What keeps the bots safe

- The issue bot's AI has no tools. Code fetches what it reads and checks what it writes: known labels only,
  links only to this repo and its docs, no mentions, commands or hidden characters. The tests in
  `tests/unit/test_issue_bot.py` hold one case per attack tried.
- `@claude` answers only the owner, can't push `dev`, `master` or tags, can't edit `.claude/`, and has secrets
  scrubbed from what it runs.
- Every bot job can reach only GitHub, Anthropic and the package registries it needs.
- Still open: plain-English misdirection in a reply (every reply says it's an automatic first look), and a
  hijacked `@claude` could still merge a PR into `dev`. CI then refuses to publish and its `owner-pushes-only`
  job fails as the alarm, but the commit stays until the owner reverts it.

Contributing with your own AI tools? See [AI_POLICY.md](../AI_POLICY.md).
