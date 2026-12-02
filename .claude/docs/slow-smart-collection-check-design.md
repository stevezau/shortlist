# Slow smart collection check

Status: shipped in v1.16.1. Covers: `PlexClient.slow_smart_collections`, `pipeline._slow_smart_collection_phase`,
the `slow_smart_collections` run stat, a notification card and a run-page callout. User-facing explanation:
"Runs are slow on a big TV library" in `docs/guides/troubleshooting.md`.

## Why

On the owner's server every change to a row in TV Shows took 10-13s while Movies took 0.7s, and those changes
were ~80% of a 75-minute nightly run. Measured from Plex's verbose log and a CPU profile: after any collection
membership change, Plex re-evaluates every smart collection in that library ("Collections: Refreshed attributes
for N collections in section 2"). One Kometa-made smart collection, "New Shows for You", whose only condition was
`episode.unwatched=1`, scanned all ~120k episodes and took 8.4-11s of each 9.3-11.9s refresh. Rewriting it as
`show.unwatchedLeaves=1` returned the identical 320 shows in the same order and cut TV changes from 11.1s to
1.4s. Other owners with big TV libraries and Kometa will see only "runs are slow", so the check names the
collection and the change that fixes it.

## Decisions

- **Read each smart collection's rule and flag the one pattern proved slow** (owner's choice). Deterministic and
  cheap; it misses patterns not yet identified, which is accepted until one turns up. Rejected: timing Shortlist's
  writes per library (needs thresholds a busy Plex can trip), a Settings button (owners would not press it), and
  daily background timing of every smart collection (load on every server; full fetches of 2,000 items look slow
  while Plex's own count-only re-check takes milliseconds).
- **Shortlist never fixes the collection** (plex-safety rule 4): it only names it.
- **Pattern:** a smart collection in a show library (`type=2` content) whose conditions are exactly one
  `episode.unwatched=1` (sort and limit are not conditions): `plex_pms.is_unnarrowed_episode_unwatched`. Not
  flagged: `episode.unwatched=1` combined with any other condition (the owner's "Unfinished Series" and "Limited
  Series" evaluate in <=0.24s).
- **Size gate:** flag only when the library holds more than 20,000 episodes (`MIN_EPISODES_FOR_SLOW_RULE`; read
  with `section.totalViewSize(libtype="episode")`). Scan cost grows with episode count (120k episodes: 3.3s
  count-only when idle, 8-11s during a run). A section whose count cannot be read is skipped with a warning.
- **Only libraries some row targets are reported** (`ctx.delivery_sections`): a slow rule in a library Shortlist
  never writes to costs a run nothing.
- **When:** each live and dry run with people, after collection ordering; a privacy sync skips it. Read-only. A
  failed read is logged, never fails the run, and leaves the stat unwritten so the last finding stays up; an empty
  list clears the card.
- **Output:** the `slow_smart_collections` run stat (`{library, collection, rule}` entries), a run-page callout, and
  one owner notification (`notifications._slow_smart_collections`, reading the newest run's stats). The card id is
  built from the flagged ratingKeys, so a dismissal holds until a different collection is flagged.
- **Message** (follows `.claude/rules/writing.md`): what is slow, then what to do. In Plex, change the rule
  "Episode Unwatched" to "Unwatched Episodes" (Plex Web's own labels); if Kometa made it, change `episode_unplayed`
  to `unplayed_episodes` there, or Kometa will put it back.
- **Fixture:** `tests/fixtures/pms_smart_collection_rules.json` is a real collection listing with `content` URIs
  (plex-safety rule 11).
