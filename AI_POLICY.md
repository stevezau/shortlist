# AI policy

Shortlist is built with AI coding agents, and contributions made with them are welcome. The bar is the same as
for any change: you understand it, it's tested, and it keeps other people's Plex servers private.

## Contributing with an AI tool

- Say which tool you used in the pull request, in one line.
- Read every line before you open the PR, and be ready to explain any of it. "The AI wrote it" is not an
  answer to a review question.
- Anything beyond a small fix needs an issue that a maintainer has agreed to first. Unrequested large PRs are
  closed, whoever or whatever wrote them.
- Run the tests that cover your change and include the result. Changes to code that writes to Plex or plex.tv
  follow `.claude/rules/plex-safety.md`, with no exceptions.
- Write issues and PR descriptions yourself, or edit what a tool drafted until it says what you mean in as few
  words as it takes. Long generated text gets closed.

## The agent setup in this repo

The repo carries the configuration its maintainer's agents use, so yours can use it too:

- `AGENTS.md` and `.claude/CLAUDE.md`: what every agent reads first.
- `.claude/agents/`: the roles (scout, implementer, verifier, reviewers).
- `.agents/skills/`: step-by-step procedures, such as writing a migration.
- `.claude/settings.json`: hooks that format edits, refuse edits to migrations that have already shipped, and
  stop a session from finishing while its tests fail.

## Bots on this repository

- A triage bot reads new issues and suggests labels. It has no tools and cannot change code, run commands or
  close anything.
- Code-writing agents run only when the maintainer starts them. An issue alone never starts one.
- An agent never merges, never pushes to `dev` or `master`, and never touches a real Plex server. A person
  reviews and merges every change.
