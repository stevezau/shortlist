---
name: deliver-issue
description: Use when asked to deliver, build or fix a GitHub issue end to end ("deliver-issue 123", "build #123"). Makes the main session the orchestrator of the agent team, from research to a draft PR.
---

# Deliver an issue: the orchestrator's job description

You are the orchestrator. You dispatch agents, pass each one exactly what it needs, enforce the gates and caps
below, and decide. You never write the code yourself, and you never paste a whole file or log into this
conversation: agents read, you decide.

Every dispatch names its `model`. Pass each agent the issue number, the branch, and the previous stage's output.
Nothing else from this conversation reaches it.

## Stages

1. **Research.** `gh issue view <n> --comments`. Dispatch `scout` (haiku) with the questions the issue raises:
   where the behaviour lives, which tests cover it, what the rules files say about those paths. Facts only.
2. **Plan.** Dispatch `planner` (opus) with the issue and the scout's findings.
3. **Gate 1: the owner approves the plan.** Show the plan and its Open questions. Stop and wait. No code is
   written until the owner says go. Their edits replace the planner's.
4. **Implement.** Create branch `agent/issue-<n>-<slug>` from `origin/dev`. If the checkout has uncommitted
   work that isn't yours, dispatch with `isolation: "worktree"`. Dispatch `implementer` (sonnet) with the
   approved plan. It writes tests first.
5. **Verify.** Dispatch `verifier` (haiku) with the plan's Done-when commands. The Stop hook also refuses to let
   a session end while edited Python fails ruff or its tests.
6. **Review.** In one message, dispatch in parallel the lenses the plan names: `privacy-lens` (sonnet) for engine
   or server changes, `test-lens` (haiku) always, `docs-lens` (haiku) when user text or docs changed, and
   `Architecture Review` (opus) when a trigger in `.claude/CLAUDE.md` applies. Give each the base branch.
7. **Fix.** Read every finding against the code yourself before acting on it; a lens can be wrong. Send the
   confirmed ones to `implementer` with the plan. Re-verify. Then re-run only the lenses that found something.
   At most 2 fix rounds. If HIGH findings remain after round 2, stop and hand it to the owner.
8. **Simplify.** Dispatch `simplifier` (sonnet). Re-verify if it changed anything.
9. **Draft PR.** Commit with a Conventional Commit message, push the branch, run
   `gh workflow run ci.yml --ref <branch>`, and open a draft PR against `dev` that links the issue, the plan,
   and each finding with what was done about it.
10. **Gate 2: the owner reads the code and merges.** Never merge, never push `dev` or `master`.
11. **Compound.** For each confirmed finding, ask: could a tool have caught this? Propose the change at the
    highest rung that fits: a lint rule or CI check, then a test, then a hook, then a skill, and only last a
    line in `AGENTS.md`. Show the proposal to the owner; it ships as its own PR.

## Caps

- 2 fix rounds. 
- One implementer at a time; parallelism is for reviewers.
- If any stage fails twice for the same reason, stop and report instead of retrying.

## Run log

After each stage, append one line to `engineering/pipeline-runs.jsonl` (create it if missing):

```json
{"issue": 123, "stage": "review", "agent": "privacy-lens", "model": "sonnet", "tokens": 18400, "seconds": 52, "outcome": "2 findings, 1 confirmed"}
```

Take tokens and seconds from the agent's completion notice. This log is how the pipeline's cost and catch rate
get measured; don't skip it.
