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
strings in `web/src`, notifications, row names and anything else written into Plex. Not code comments, `.claude/`
or commit messages. The test: does the reader need the sentence to decide or do something? If not, cut it.

## Rules

- **Task first.** How it works comes after, under its own heading, or not at all.
- **One home per fact.** Explain it on the page or screen that owns it and link there from elsewhere.
- **No history or internals**: no "used to", issue or migration numbers, function or column names, or
  measurements from our own server. A version number only where the reader must check theirs.
- **Plain statements.** Say Y, not "not X, it's Y" or "Y rather than X".
- **No em or en dashes** as punctuation.
- **No padding words**: genuinely, deliberately, simply, quietly, seamless, robust, effortless, powerful,
  worth knowing, it's important to note, under the hood, out of the box, the best part.
- No rule of three, taglines, closing summaries, decorative emoji or `**Label:**` on every bullet. Sentence-case
  headings. Bold only a UI name the reader has to find.
- **UI text earns its place.** No hint if the label says it. A hint is one sentence; a "How does this work?" panel
  is three lines and a docs link. Text under a figure or status only when the owner acts on it: healthy and zero
  states show nothing. No " · " chains, and no tooltips about billing, caching or code.
- **Reassure once**, on the control where someone would worry.
- **Errors** say what failed, then what to do. Use the shared helpers in `web/src/lib/`. Never blame the user or
  say only "Something went wrong".
- Warnings that protect the server or privacy stay: cut padding, never facts.
- Be specific: a number, a name, an example.

## Glossary (one name per concept)

- **row**: what Shortlist builds. "Collection" only for Plex's own Collections tab. Never strip or hub.
- **Home screen** and **Recommended shelf** ("shelf"): where a row shows. Never "Plex Home" for the screen.
- **share filter**: the per-account Plex filter that hides others' rows. "Restrictions" means only Plex's
  parental-control profiles.
- **dry run**: a run that writes nothing to Plex. **Safe mode**: the switch that makes every run a dry run.
- **watching account**: the owner's second Plex account. Moving history there is "copy watch history".
- **person / people**; **user** only for the Users page and Plex account settings. Never viewer.
- **pick**: a title in a row. Never "seed"; say "a title they watched".
- **AI web search**: the optional AI discovery feature.
- **Overseerr**: covers Jellyseerr and Seerr; name all three once, on the settings page.

## Changelog entries

One line per change: what changed for the person upgrading, with the issue link. No internal names or rationale.

## Checking

`python scripts/check_prose.py` catches only the mechanical tells. Reread as someone new to Shortlist.
