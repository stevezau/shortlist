# AI modernisation plan: an agent pipeline for Shortlist

Goal: develop Shortlist the way leading teams build with agents in late 2026, and be able to explain and defend
every piece. Written 2026-12-03 against `dev` at `242560ff`, from three research passes: Anthropic's own
practice, the wider industry, and 15 public repos.

Constraints that bind every phase:
- `.claude/rules/plex-safety.md` applies to everything.
- The product needs no AI key.
- One container with SQLite.
- Nothing environment-specific, and nothing derived from real watch history, goes in the public repo.
- An agent never pushes `dev`, never merges, and never writes to a real Plex server. A `dev` push is a
  production deploy.

## At a glance

Today the agent team exists, but it lives in `~/.claude` and in chat. Only you can run it, nobody browsing the
repo can see it, and it works only while you sit there. The plan moves it into the repo, makes it run on your
trigger, and measures it.

1. **Put the team in the repo (Phase 1).** AGENTS.md with the team roster, every agent file, the orchestrator's
   instructions, and hooks that enforce the rules. Anyone who clones the repo gets the same team. Proof: a
   session with an empty home directory runs the same agents.
2. **Make the pipeline one command (Phase 2).** `deliver-issue 123` runs research, plan, your approval, build,
   test gate, parallel review and draft PR, then turns lessons into rules. Proof: 3 PRs it produced, with cost
   and outcome for every stage.
3. **Let it run without you watching (Phases 3 and 4).** A goal loop that can't stop until the tests pass, the
   same pipeline as an Agent SDK script, an `@claude` comment that starts it on GitHub, and a triage bot for
   strangers' issues. Proof: comment `@claude deliver` on an issue, get a draft PR.
4. **Prove what works (Phase 5).** Parallel reviewers vs one, cheap vs expensive models, two coders vs one, on
   this repo. Proof: a one-page write-up with numbers.
5. **AI inside the product (Phases 6 and 7).** Evals, then vector search (#168), then the framework comparison.

Phases 1 to 5 are the evidence for an interview. Each ends with a one-page note in `engineering/`.

Status, 2026-12-06 (on `dev`):
- Built: seven agents (scout, planner, implementer, verifier; reviewers code-review, safety-review and
  docs-review, which replaced privacy-lens, test-lens, docs-lens, simplifier and Architecture Review on
  2026-12-06), five skills (`deliver-issue`, `privacy-change`, `release`, `write-migration`,
  `scoped-tests`), four hooks with tests,
  AGENTS.md, `.claude/README.md` (the map), `AI_POLICY.md`, CodeQL,
  zizmor, actionlint and a basedpyright ratchet on the engine. A release reuses the branch's green run.
- On GitHub: `@claude` for the owner (as the Claude app), the issue bot (labels, duplicates, a filtered first
  reply, `needs reply` / `waiting response`, stale close), rulesets keeping agents off `master`, `v*` tags and
  direct `dev` pushes.
- Proven: #203 went from `@claude deliver` to PR #207 (merged) with the full review stages.
- Done 2026-12-06: harden-runner in block mode on the issue bot and `@claude`, the red-team note
  (now the "What keeps the bots safe" section of `.claude/README.md`), nested AGENTS.md for the engine and web, the `privacy-change` and
  `release` skills, and compound changes as tests (`tests/unit/test_workflow_policy.py`: no `--tools ""`, no
  tool-holding Claude on untrusted events, only the owner's push publishes).
- ARCHITECTURE.md written 2026-12-06 (drafted by an agent; read and edit it so you can defend it).
- Proven again 2026-12-06: #213 (engine) and #214 (privacy, Overseerr tags) went from `@claude deliver` to
  merged PRs #216 and #215. The first builds stopped before verify: pytest-serialize counted the Claude CLI's own
  argv (`--allowedTools "Bash(pytest *)"`) as a running pytest. Fixed in the hook, with tests. #214 then ran all
  four reviewers on GitHub; #213 skipped its reviewers in both builds, so they ran locally.
- Fixed 2026-12-06: the stop gate now refuses to end an `@claude` run until the reviewers its diff needs were
  dispatched (`SHORTLIST_REQUIRE_REVIEWERS`). Why #213 skipped them stays unknown (the transcript is hidden),
  but #217, the first build under the gate, ran all of them; merged as #218.
- The issue bot writes as `stevezau-bot` (the owner's GitHub App, Issues only) instead of github-actions[bot].
- Phase 6a, 2026-12-06: error analysis of 100 real AI picks (off-repo) found 96% on-taste, so the owner dropped
  the per-call records, the output checks and the judge. Shipped only the two bugs it found: watched titles
  offered to the AI, and years printed twice. The judge moved to #168 (6b; its decisions are a comment on the
  issue).
- Phase 3 closed 2026-12-06 with nothing added: the owner chose the standard setup. A goal mode that locked
  tests, `deliver.py` (plan to pushed branch, proven for $2.08) and a long-running harness were built and
  proven, then dropped as over-engineered. The existing stop gate, CI, `@claude deliver` and the owner's PR
  review cover the need. Phases 5 and 6b build their own runners, off-repo, if they need one.
- Not started: Phases 5 and 6b. Phase 7 was dropped by the owner on 2026-12-06 as overkill.

## 1. Where Shortlist is today

- **Your role pipeline lives in `~/.claude`, where only you can use it.** It has `scout` (haiku), `implementer`
  (sonnet), `verifier` (haiku), the superpowers plugin (brainstorm, plan, subagent build, review) and Orca for
  parallel workers. CI, Codex and contributors see none of it.
- **The repo itself has:** `.claude/CLAUDE.md` (109 lines), 9 rules files (420 lines, 6 path-scoped), one agent
  (`architecture-review`) and one hook (pytest serialise). There is no AGENTS.md, no skills, no AI in CI and no
  type checker.
- **Corrections to the brief:**
  - #198 is closed.
  - There are 6,915 Python test functions, not about 3.4k.
  - The coverage gate is 80%; the 95% figure is unconfirmed.
  - The lock mismatch is already caught in CI.
  - The vector work is #168.
  - `/goal`'s evaluator reads the transcript and cannot run commands.
  - The action's security doc says "reduces but does not eliminate prompt injection risk".

## 2. What leading teams do (Dec 2026)

Labels: [DOC] official docs · [BLOG] vendor engineering post · [TALK] interview/talk · [REPO] a public repo's
files · [STUDY] paper or measured study · [PRAC] practitioner write-up. Items marked * were read only as search
excerpts; check them before quoting.

**Verification beats agent count.**
- Anthropic's top recommendation is to give the agent a pass/fail check. Boris Cherny (Claude Code's creator)
  says this "2-3x the quality". [DOC] code.claude.com/docs/en/best-practices · [TALK] x.com/bcherny, 2026-01-02
- Enforce "done" with a `Stop` hook (exit 2 sends it back to work), `/goal`, or a fresh-context `/code-review`.
  [DOC] code.claude.com/docs/en/goal
- The industry consensus is one agent plus a strong harness (tests, lint, environment), with verification as the
  bottleneck. Geoffrey Huntley, who popularised the "Ralph" loop, says software factories "haven't been
  cracked". [PRAC]

**Context files are short maps, and AGENTS.md is primary.**
- Anthropic's limit is under 200 lines, with nothing Claude can read from the repo, no architecture tour, and
  no IMPORTANT or all-caps emphasis. [DOC] best-practices
- In the 15 repos, root files run 40 to 270 lines (vscode 7, next.js 532). AGENTS.md is primary, and CLAUDE.md
  is a stub or symlink. Many add nested per-directory AGENTS.md files. [REPO] uv, ghostty, cloudflare,
  posthog, pydantic-ai
- OpenAI's harness-engineering post uses an AGENTS.md of about 100 lines as a table of contents, with versioned
  docs as the source of truth and custom linters for architecture. [BLOG] openai.com/index/harness-engineering,
  2026-02-11*

**Mechanical enforcement goes in tooling, not prose.**
- Anthropic: a rule with no exceptions belongs in a hook or deny rule. [DOC]
- PostHog writes down where each convention gets encoded, in order: linter, then lint-staged, then skill, then
  instruction file. [REPO] posthog `.agents/agent-automation.md`
- vercel/ai pairs each guideline with an executable verifier. [REPO] `.agents/guidelines` + `.agents/verifiers`
- OpenAI's Codex review rules: a few scoped rules in AGENTS.md raised required-finding recall from 58% to 98%,
  with mechanical checks left to CI. [BLOG]*

**Skills are the shared procedure format.**
- Skills load only their description until used. Keep each SKILL.md under 500 lines, and capture approaches
  that worked as skills. [BLOG] anthropic.com/research/equipping-agents-for-the-real-world-with-agent-skills
- Common layout: `.agents/skills/` with `.claude/skills` symlinked to it, so Claude, Codex and Cursor share
  them. next.js has about 20 skills, sentry 35 or more, posthog over 100. [REPO]

**Pipelines are a manager over isolated workers. Swarms underperform.**
- HumanLayer's research → plan → implement method is now staged further (QRSPI). Each stage stays under 40
  instructions, research is facts only, and "read code, not plans". [TALK] Horthy 2026*
- Every's "compound engineering": plan, work, review with parallel reviewers, then compound (turn each lesson
  into a rule). Humans own plan and review. [PRAC] every.to/guides/compound-engineering
- Cursor's swarm failed with flat agents coordinating through locks, then worked with recursive planners and
  isolated workers. [BLOG] cursor.com/blog/self-driving-codebases*
- Anthropic's C compiler used 16 agents with no orchestrator, task locks as files, and a near-perfect test
  oracle. [BLOG] anthropic.com/research/building-c-compiler
- Dynamic workflows (JS scripts that fan out subagents) are for audits and migrations, and they counter
  agentic laziness and self-preference. [DOC] code.claude.com/docs/en/workflows
- Anthropic's long-running-agent harness: an initializer session, then one feature per session, a progress
  file, and a JSON feature list where only `passes` may change. [BLOG]
  anthropic.com/research/effective-harnesses-for-long-running-agents

**What the measurements say about fan-out.**
- Parallel subagents cost 1.4 to 3.8 times the tokens for gains of 0 to 5 points on bounded tasks. A "check
  your work" line recovers most of the gain. [STUDY]*
- Parallel planners and reviewers pay off, and parallel implementers plateau. [STUDY]*
- Cheaper models for code review cut cost 45 to 83% with no significant loss. [STUDY]*
- Faros (22k developers): throughput up 34%, bugs per developer up 54%, review time five times longer. [STUDY]*
- claude-flow did nothing in an independent A/B test. A 13-agent Paperclip setup duplicated work and a head
  agent re-delegated forever. [PRAC]*

**Autonomy is earned in steps, and nobody auto-writes PRs from issues.**
- None of the 15 repos lets an issue alone start a PR. Triage, dedupe and review run autonomously and write
  only labels and comments. Code-writing agents start on an `@claude` from a maintainer or on a maintainer's
  label. [REPO]
- Factory frames this as an autonomy dial: humans review spec, PR and merge first, and only low-risk work
  auto-merges. [BLOG]*

**GitHub hardening patterns in the wild.**
- Default to `permissions: {}`, gate on author association or org membership, and pin SHAs. [REPO] pydantic-ai,
  temporal, cloudflare
- anthropics/claude-code runs Claude only on an egress-firewall runner with a host allow-list, Workload
  Identity Federation instead of a static key, and a CI check that enforces it. [REPO]
- uv and ruff route privileged events through a dispatcher instead of `pull_request_target`, and run a lint
  that blocks dangerous triggers. [REPO]
- GitHub Agentic Workflows (gh-aw), GA since 2026-10-28: markdown-defined agents that are read-only by default
  and write through "safe outputs". vscode and pydantic-ai use it. [BLOG][REPO]
- Ghostty and uv publish an AI contribution policy. Ghostty takes AI PRs only for accepted issues and vouches
  first-time contributors. [REPO]

**What this changes for Shortlist:**
- Build the harness and gates first; pipeline shape comes second.
- AGENTS.md short and primary.
- Skills shared across tools.
- Lessons compound into lint rules and tests, not prose.
- One implementer with parallel cheap reviewers.
- Code-writing agents start only when you trigger them.
- A measured multi-agent experiment that tests the literature's claims on this repo, instead of a swarm
  showcase.
- Paperclip and claude-flow are dropped: the evidence says they cost more and do less.

## 3. Target setup

Files:
- `AGENTS.md`: under 150 lines. Commands, the invariants an agent can't see in code, where to encode a new
  rule, a "Team" section, and links. Nested `shortlist/engine/AGENTS.md` and `web/AGENTS.md` take what is only
  true there.
- The "Team" section: the roster (each agent, its job, its model), the delegation rules now in your global
  `~/.claude/CLAUDE.md` (which agent for which job, raw output never lands in the main thread), and a pointer
  to `deliver-issue`. Codex and other tools read AGENTS.md and skills but not `.claude/agents/`, so this section
  is what makes the team usable from any tool.
- `.claude/CLAUDE.md`: `@AGENTS.md` plus Claude-only parts (agents, hooks, Architecture Review triggers).
  `.claude/rules/` shrinks to what the hierarchy can't move into a linter, test, hook or skill.
- `.agents/skills/`, with `.claude/skills` symlinked to it: `deliver-issue`, `write-migration`,
  `privacy-change`, `release`, `scoped-tests`.
- `.claude/agents/`: `scout`, `planner`, `implementer`, `verifier`, `simplifier`, `architecture-review` and
  three cheap lens reviewers.
- `.claude/settings.json`: the hooks.
- `ARCHITECTURE.md`: for humans, written by you. Anthropic says not to put an architecture tour in agent
  context, so agents get a link only.
- `AI_POLICY.md`: how AI-assisted contributions are accepted.
- `.github/workflows/`: triage, `@claude` for the owner, CodeQL; zizmor and actionlint run in CI.

The orchestrator is the main session (Opus) running the `deliver-issue` skill. That skill is the orchestrator's
job description: the stages in order, which agent runs each one on which model, what each agent hands back, the
two human gates, the fix-round cap and a turn cap. Phase 3 writes the same orchestration as code
(`scripts/agents/deliver.py`) so it runs headless. Each agent file states its goal, its inputs, its output
format and when it is done.

Pipeline (the `deliver-issue` skill driving a saved workflow):

```
research (scout, facts only) ─► plan (planner) ─► [you approve] ─► implement (one implementer, TDD, worktree)
 ─► verify (Stop-hook gate: scoped tests, ruff, pyright) ─► review (lenses in parallel, cheap models;
 architecture-review on risky paths) ─► fix, max 2 rounds ─► simplify ─► draft PR ─► [you read the code and merge]
 ─► compound (each confirmed finding becomes a lint rule, test, hook, skill or AGENTS.md line, in that order)
```

| Agent | Model | Tools | Job |
|---|---|---|---|
| orchestrator (main session + `deliver-issue`) | opus | all | Runs each stage, enforces gates and caps, never writes code itself |
| `scout` | haiku | read-only | Facts from the code, no opinions |
| `planner` | opus | read-only | Plan with files, interfaces, tests and a checkable "done when" |
| `implementer` | sonnet | edit, bash | Test-first code in its own worktree |
| `verifier` | haiku | bash | Scoped tests, ruff, pyright; pass/fail only |
| `simplifier` | sonnet | edit | Removes what the diff doesn't need |
| `architecture-review` | opus | read-only | Exists; Plex-safety shapes on risky paths |
| `privacy-lens`, `test-lens`, `docs-lens` | haiku/sonnet | read-only | One concern each, run in parallel |

## 4. Phases

Effort is your hours. Cost is estimated; record the real figure (`total_cost_usd`, Claude Code OTel). Everything runs on your
subscription; no API key is needed. Cost figures are what the same tokens would cost on the API, so read
them as how much of your usage limits a phase uses.

### Phase 1: The harness

Tasks:
- Write `AGENTS.md` and the nested files by hand. Turn CLAUDE.md into a stub. Remove lines the code already
  says, and remove emphasis-only wording.
- Move `scout`, `implementer` and `verifier` into the repo, with models pinned. Each file states goal, inputs,
  output and done-when.
- Write the "Team" section of AGENTS.md: roster and delegation rules.
- Add hooks: format and lint after each edit, deny edits to frozen migrations, and a `Stop` gate that runs the
  scoped tests plus ruff on changed files.
- Run pyright in basic mode over `shortlist/engine/` in CI.
- Add `.agents/skills/` with the symlink. Start with `write-migration` and `scoped-tests`.
- Hand-write `ARCHITECTURE.md` to replace `.claude/docs/shortlist-architecture.md`.

Learn: how each tool loads context, hooks as guarantees, skills and progressive disclosure, typed feedback.

By hand: AGENTS.md, ARCHITECTURE.md, and the encode-where rule. Delegate: hook scripts and their tests, pyright
fixes outside `privacy.py`, skill drafts (you edit them).

Done when: the section 5 issues are closed.

Effort: 15–20 h. Cost: under $30.

### Phase 2: The pipeline, local

Tasks:
- Add `planner`, `simplifier` and the three lens agents.
- Write the `deliver-issue` skill and its workflow script. Each stage logs cost, time and outcome to
  `.claude/pipeline-runs.jsonl` (gitignored).
- Run it on 3 backlog issues of rising risk: UI, engine, share filters.
- After each run, do the compound step by hand, following the encode-where rule.

Learn: staged context handoff (what the plan must contain so the implementer needs nothing else), parallel
review fan-out, bounded fix loops, compounding.

By hand: the workflow control flow, the planner and lens prompts, and reading every diff. Delegate: prompt
drafts and logging.

Done when:
- 3 draft PRs come from the pipeline.
- Every stage in the run logs has cost and outcome.
- At least 2 compound changes have landed as a lint rule, test or hook, not as prose.

Effort: 20–30 h. Cost: $50–150.

### Phase 3: Autonomy, with the proof outside the model

Tasks:
- `/goal` on top of the pipeline. The Stop gate is the proof, and a hook denies edits to tests, fixtures and
  hooks during a goal run.
- The long-running-agent pattern on #168's experiment: initializer, one arm per session, a progress file, and a
  JSON feature list where only `passes` changes.
- `scripts/agents/deliver.py`: the same pipeline on the Claude Agent SDK, headless.

Learn: completion conditions vs evaluators, reward hacking, the Agent SDK, turn and spend caps.

By hand: the SDK orchestrator and the gate. Delegate: the #168 arm runs.

Done when:
- The SDK script takes an approved plan to a draft PR without help.
- A test shows the Stop gate refusing to stop on a failing check.
- A hook test shows the deny on fixture edits.

Effort: 15–20 h. Cost: $50–200.

### Phase 4: Agents on GitHub events

Split by trust, and keep every agent off the dev machine. Text from strangers reaches only a model with no
tools. Work you start yourself runs with write access, on a throwaway runner, on your subscription.

Why the split: the dev machine can SSH to production, holds a password-manager session and API keys, and can
reach the live container. An agent there that reads a stranger's issue is one prompt injection away from all of
that. A GitHub runner holds nothing but a subscription token the model can't reach (it has no tools) and a
GITHUB_TOKEN scoped to one job.

On GitHub Actions (untrusted input; no API spend):
- Triage on `issues: opened` with claude-code-action authenticated by `claude_code_oauth_token` (from
  `claude setup-token`, so it runs on your subscription). The agent gets no tools: it returns structured output
  and `scripts/issue_bot.py` applies it. Built 2026-12-06 as two CLI calls, both with `--tools=`: the first
  classifies and names repo files, `scripts/issue_context.py` reads those (tracked public files only), and the
  second writes a short reply. The model can't read files, run commands or reach the network, so there is
  nothing in the job for an injection to extract. The reply is posted only if it passes `clean_reply` (no
  outside links, mentions, code blocks, commands, HTML or token-like strings); fixed text replaces it otherwise.
  Big repos (anthropics/claude-code, microsoft/vscode) post no AI text at all; this goes one step further, with
  the reply as the only free text and the filter as its guard. Comments run no model: a non-owner comment adds
  `needs reply`, the owner's clears it, and `stale.yml` closes `waiting response` issues after 21 days.
- Optionally rebuild it in gh-aw with safe outputs and compare.
- Workflow hygiene: `permissions: {}` by default, zizmor, CodeQL, harden-runner in egress block mode.
- `AI_POLICY.md` for contributors.
- Red-team the triager in a separate private repo.

Your own triggers, on GitHub Actions (subscription; built 2026-12-04, replacing the Orca bot design):
- `.github/workflows/claude.yml`: a comment containing `@claude` from the repository OWNER starts Claude Code on
  a fresh runner. "@claude deliver" on an issue runs `deliver-issue` to its plan; a later "go" continues to a
  draft PR. It runs on the same `CLAUDE_CODE_OAUTH_TOKEN` as triage, so no API key and no Orca bot.
- The runner is the sandbox: it holds none of the dev machine's credentials. An Orca bot on the dev machine
  would need its own tool deny rules, an Orca GitHub app, and a bot created from inside Orca.
- The ruleset "Only the owner updates release branches" rejects any push to `master` that isn't the
  owner's (proved with a probe workflow: GH013 for the Actions token, the owner's push accepted). Since
  2026-12-06 `dev` has its own ruleset, "Only the owner pushes dev directly": direct pushes are still the
  owner's only, but a pull request can merge (see `release-and-branching.md`).
- Injection-hardened, since `@claude deliver` on a stranger's issue still reads their text: no `actions`
  permission, secrets scrubbed from subprocesses, pushes only to the action's own `agent/` branch, `v*` tags
  owner-only too, and the skill takes a plan approval only from the owner's comments.

Learn: event trust levels, why the runner is the sandbox, token scopes, safe outputs, egress control,
per-run tool policy.

By hand: the threat model, the triage workflow, the `@claude` workflow, the red-team cases. Delegate:
CodeQL, zizmor.

Done when:
- zizmor and actionlint pass.
- A test proves the triager applies nothing outside the enum.
- The red-team note lists each attack and its result.
- An `@claude deliver` comment on an issue becomes a draft PR.
- A comment from any account other than the owner triggers nothing (the job's OWNER check).

Effort: 15–20 h. Cost: nothing beyond your subscription.

### Phase 5: Test the literature on this repo

Three hypotheses from section 2, each on the same 5 issues, 2 runs per arm:
1. Parallel lens reviewers find more confirmed bugs than a single reviewer, for less than double the cost.
2. Haiku/sonnet lenses match opus lenses on confirmed findings.
3. Two implementers in parallel worktrees beat one, or they don't (the literature says they plateau).

Optionally, run a small context-file ablation: current config vs stub vs none, on 5 privacy fixes.

Learn: honest agent benchmarking, variance, and cost accounting.

Done when: `engineering/multi-agent.md` states each hypothesis, the result with its spread, and the cost.

Effort: 10–15 h. Cost: $150–400.

### Phase 6: AI inside the product

- Evals first. Record each provider call as an `events` row (no prompt text). Do error analysis on 100 real
  outputs, off-repo. Build one binary judge validated at TPR and TNR of at least 80%. Run deterministic CI
  checks on recorded outputs. OTel stays off by default.
- Then #168 as written: sqlite-vec plus FTS5 with RRF, a pluggable embedder, and watch history kept local.
  Score it with `shortlist/engine/eval/replay.py` on a frozen off-repo split, using the Phase 3 harness.

Done when: #168's own "Done when", and the judge's validation report meets its bar.

Effort: 40–60 h. Cost: $50–150.

### Phase 7: Framework literacy (outside the repo)

Rebuild one AI call (theme to title list) three ways: LangGraph, Pydantic AI, and the raw SDK. Write up what
each bought. Write a one-page explainer of Shortlist's MCP server. Shortlist keeps the raw SDKs.

Effort: 10–15 h. Cost: under $20.

### Every phase ends with

Five questions about the phase's code, answered without an agent. Then a note of at most one page in
`engineering/`: what you built, the number that proves it, and what didn't work.

## 5. Phase 1 issues (drafts, not created)

### Make AGENTS.md the canonical agent config

```
## Problem

The agent config is Claude-only and mostly agent-written. Codex and other tools don't read it, and Anthropic's
guidance and the 2026 context-file study both say a short, human-written map beats a long generated one.

## Done when

- AGENTS.md at the root, under 150 lines, written by me: commands, invariants the code can't show, where to
  encode a new rule (linter > test > hook > skill > AGENTS.md), links.
- shortlist/engine/AGENTS.md and web/AGENTS.md hold what's only true there.
- .claude/CLAUDE.md is `@AGENTS.md` plus Claude-only parts.
- `wc -l AGENTS.md` < 150, and a fresh Codex and a fresh Claude session each answer "what must happen before a
  row is promoted?" from it.
```

### Move the role agents and skills into the repo

```
## Problem

scout, implementer and verifier live in my ~/.claude, so CI, contributors and other tools can't use them, and
the repo has no skills.

## Done when

- .claude/agents/{scout,implementer,verifier}.md with model and tools pinned, each stating its goal, inputs,
  output format and when it is done.
- AGENTS.md has a "Team" section: each agent's job and model, and the delegation rules (which agent for which
  job; raw command output never lands in the main thread).
- .agents/skills/{write-migration,scoped-tests}/SKILL.md, with .claude/skills symlinked to .agents/skills.
- A session with HOME set to an empty directory can dispatch all three agents and list both skills.
- The ~/.claude copies are deleted.
```

### Hooks for what must always happen

```
## Problem

Rules ask agents to format, never to edit a migration that already ran, and to finish only when tests pass.
Prose guarantees none of it; 0070 and 0082 shipped after a frozen migration was edited.

## Done when

- PostToolUse on Edit|Write runs `ruff format` and `ruff check --fix` on the edited .py file.
- PreToolUse denies Edit|Write to a migration scripts/check_migration_freeze.py reports frozen.
- A Stop hook runs ruff and the tests for changed files and exits 2 while they fail.
- `bash -n` passes on every hook; tests/unit/test_claude_hooks.py drives each with recorded hook-input JSON and
  asserts the decision.
```

### Type-check the engine with pyright

```
## Problem

No type checker, so agents get type errors from tests or production instead of in seconds.

## Done when

- `pyright shortlist/engine` exits 0 in basic mode; every ignore has a reason.
- CI's lint job runs it; a deliberate type error on a branch fails the job.
```

### Hand-write ARCHITECTURE.md

```
## Problem

.claude/docs/shortlist-architecture.md was mostly written by an agent and sits where only agents look. I need
one I can defend, and agents need a link, not a tour.

## Done when

- ARCHITECTURE.md at the root, written by me without an agent.
- The old file is deleted; `rg shortlist-architecture` returns nothing.
- An agent checks each claim against the code; I fix what's wrong by hand.
```
