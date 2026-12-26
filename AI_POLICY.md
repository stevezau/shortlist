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

The repo carries the configuration its maintainer's agents use, so yours can use it too. Start with
`AGENTS.md`.

## Bots on this repository

- A bot reads each new issue. It labels it, links likely duplicates, and posts a short first reply: where a bug
  likely is, whether a feature already exists, or which details are missing. It has no tools: it can't read
  files, run commands or reach the network, and it sees only the issue and public repo files. Its reply is checked
  before posting (no outside links, mentions, commands or code blocks). The maintainer reads every issue.
- An issue that waited three weeks for details the bot asked for is closed. Comment to reopen it.
- Each pull request into `dev` gets an AI review. On one from a fork, the maintainer starts it by hand. It can't
  edit code or merge.
- Code-writing agents run only when the maintainer starts them. An issue alone never starts one.
- An agent never merges, never pushes to `dev` or `master`, and never touches a real Plex server. A person
  reviews and merges every change.
