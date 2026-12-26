---
paths:
  - "README.md"
  - "CHANGELOG.md"
  - "docs/**"
  - "web/src/**"
  - "shortlist/**"
  - ".github/dockerhub-overview.md"
  - "unraid-templates/**"
---

# Writing for users

Applies to every word a user reads: README, `docs/`, `.github/dockerhub-overview.md`, the Unraid template, UI
strings in `web/src`, notification text, row names and anything else Shortlist writes into Plex. Code comments,
`.claude/` and commit messages are not covered.

The test for every sentence: does the reader need it to decide or do something? If not, cut it.

## Rules

- **Task first.** Say what to do or what happens. How it works comes after, under its own heading, or not at all.
- **One home per fact.** Explain a thing once, on the page or screen that owns it. Everywhere else links there.
  Don't reword the same pitch or caveat for each place it could appear.
- **No history or internals.** No "used to", "was removed", "at the maintainer's request", "older versions", issue
  or migration numbers, rule numbers, function or column names, or measurements from our own server. Those go in
  `.claude/docs/` or commit messages. A version number belongs only where the reader must check theirs.
- **Plain statements.** Say what a thing is. No "not X, it's Y", "X rather than Y", "isn't a flaw", "a nudge, not a
  filter". Say Y.
- **No em or en dashes** as punctuation. Use a period, comma, colon or parentheses. (CI checks this.)
- **No padding words**: genuinely, deliberately, simply, quietly, seamless, robust, effortless, powerful,
  worth knowing, it's important to note, under the hood, out of the box, the best part.
- **No rule of three** for rhythm, no tagline sentences ("Ten films. One good evening."), no closing summaries.
- **Formatting.** Bold only for a UI name the reader has to find. No `**Label:**` lead-in on every bullet. No emoji
  as decoration. Sentence-case headings. Bullets only for parallel items; reasoning goes in sentences.
- **Reassure once.** "Nothing is written to Plex" belongs on the one control where someone would worry, not on
  every control nearby. "You can change this later" appears at most once per flow.
- **Helper text earns its place.** If the label says it, there is no hint. A hint is one sentence. A "How does this
  work?" panel is three lines at most and links to the docs for the rest.
- **A sub-line earns its place too.** The small text under a figure, a status or a heading appears only when it
  adds a fact the owner acts on. A healthy or zero state shows nothing ("OK" needs no "No errors"). No " · "
  chains of extra facts, and no tooltips about vendor billing, caching or how the code works.
- **Errors** say what failed and what to do next, in that order. Use the shared helpers in `web/src/lib/` rather
  than a new wording. Never blame the user, never "Something went wrong" alone.
- **Warnings that protect someone's server or privacy stay.** Cut their padding, never their facts.
- **Be specific.** A number, a name, an example. "Picks from what they watched last month" beats "smart,
  personalized recommendations".

## Glossary (one name per concept)

- **row**: what Shortlist builds. "Collection" only when pointing at Plex's own Collections tab. Never strip, hub.
- **Home screen** and **Recommended shelf**: the two places a row can show. "Shelf" alone means the Recommended
  shelf. Don't say "Plex Home" for the screen (Plex Home is Plex's managed-users feature).
- **share filter**: the per-account Plex filter that hides other people's rows. Not hide rules, exclusions,
  privacy filters or restrictions. "Restrictions" means only Plex's parental-control profiles.
- **dry run**: a run that writes nothing to Plex. **Safe mode**: the server switch that makes every run a dry run.
  Never rehearsal or test run.
- **watching account**: the second Plex account the owner watches on. Moving history to it is "copy watch history".
- **person / people** in sentences; **user** only for the Users page and Plex account settings. Not viewer.
- **pick**: a title Shortlist put in a row. Never "seed" in user text; say "a title they watched".
- **AI web search**: the optional AI discovery feature. One name everywhere.
- **Overseerr**: covers Jellyseerr and Seerr. Name all three once, on the settings page.

## Changelog entries

One line per change, written for the person upgrading: what changed for them. Issue link at the end. No migration
numbers, internal names or design rationale; those live in the commit and the PR.

## Checking

`python scripts/check_prose.py` flags dashes and padding words in the files above; CI runs it. In `shortlist/` it
reads string literals, not docstrings or log messages, and it lets the AI prompt files use dashes. It finds the
mechanical tells only. Reread what you wrote as someone who has never seen Shortlist.
