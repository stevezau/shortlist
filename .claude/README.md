# Steering the agents

The rules agents follow are in [AGENTS.md](../AGENTS.md).

```
issue ─► scout ─► planner ─► you approve ─► implementer ─► reviewers ─► verifier ─► draft PR ─► you say merge
```

[deliver-issue](../.agents/skills/deliver-issue/SKILL.md) runs that. Procedures are in
[`.agents/skills/`](../.agents/skills/) (`skills/` here links to it).

| Agent | Model |
|---|---|
| [scout](agents/scout.md) | Haiku |
| [planner](agents/planner.md) | Opus |
| [implementer](agents/implementer.md) | Sonnet |
| [verifier](agents/verifier.md) | Haiku |
| [code-review](agents/code-review.md) | Sonnet |
| [safety-review](agents/safety-review.md) | Sonnet; Opus for risky changes |
| [docs-review](agents/docs-review.md) | Haiku |
| [architecture-review](agents/architecture-review.md) | Sonnet |

## Limits

[no_merge_guard.py](hooks/no_merge_guard.py) stops honest mistakes; the GitHub rulesets are the security boundary.
It lets an agent merge into `dev` when you ask, and use `gh api` for anything but a merge, a review, a ruleset, a
file or ref write, or the override label.
Fix a common phrasing it misses or a false positive, and don't extend it to chase deliberate bypasses. An agent
holding your GitHub login could still merge into `master` or add the override label. The override label, forks,
Dependabot and changes to the review's own files are in
[release-and-branching.md](docs/release-and-branching.md).

## On GitHub

- A bot labels each new issue and may post a first reply ([triage.yml](../.github/workflows/triage.yml)). Its AI has
  no tools and only picks from lists; [issue_bot.py](../scripts/issue_bot.py) holds every sentence it can post.
- `needs reply` means someone is waiting on you; `waiting response` means the bot asked the author for details.
  Unanswered requests close after three weeks.
- Comment `@claude` on an issue or PR to plan it on a fresh runner. It is read-only until you comment `@claude go`
  ([claude.yml](../.github/workflows/claude.yml)). Only your comments start it.

Contributing with your own AI tools? See [AI_POLICY.md](../AI_POLICY.md).
