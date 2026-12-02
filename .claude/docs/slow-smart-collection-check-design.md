# Slow smart collection check: design

Approved by the owner 2026-12-03. Status: shipped in 1.16.1 (`PlexClient.slow_smart_collections`,
`pipeline._slow_smart_collection_phase`, the `slow_smart_collections` run stat, a notification card and a run-page
callout).

## Why

On the owner's server every change to a row in TV Shows took 10-13s while Movies took 0.7s, and those changes
were ~80% of a 75-minute nightly run. Cause, measured from Plex's verbose log and a CPU profile: after any
collection membership change, Plex re-evaluates every smart collection in that library ("Collections: Refreshed
attributes for N collections in section 2"). One smart collection, a Kometa-made "New Shows for You" whose only
condition was `episode.unwatched=1`, scanned all ~120k episodes and took 8.4-11s of each 9.3-11.9s refresh.
Rewriting it as `show.unwatchedLeaves=1` returned the identical 320 shows in the same order and cut TV changes
from 11.1s to 1.4s on the live run. Full evidence: memory `plex-tv-library-write-cost`, and the owner's Kometa
commit `ce069b7` in dotfiles.

Other owners will hit the same thing (big TV libraries and Kometa smart collections are Shortlist's audience),
see only "runs are slow", and blame Shortlist or Plex. The check tells them which collection and what to change.

## Goals

- Name the specific smart collection and the specific change that fixes it.
- Deterministic: no timing, no thresholds that a busy Plex can trip.
- Read-only, cheap, every run.

## Non-goals

- Timing Plex writes, a Settings button, or a background scan (all considered; see Approaches).
- Flagging any rule we have not measured to be slow.
- Fixing the collection. Shortlist never edits a collection it did not create (plex-safety rule 4).

## Approaches

1. Time Shortlist's writes per library during a run; when slow, time each smart collection and report the
   culprit. Finds unknown causes, but needs thresholds and timing noise handling.
2. A "Check Plex speed" button in Settings. Owners would never think to press it.
3. Daily background timing of every smart collection. Load on every server, thresholds that mislead (full
   fetches of 2,000 items look slow while Plex's own count-only re-check takes milliseconds).
4. **Chosen (owner):** read each smart collection's rule and flag the one pattern we proved slow. Deterministic and
   cheap; misses patterns we haven't identified, which is acceptable until one turns up.

## Design

- **Pattern flagged:** a smart collection in a show library (`type=2` content) whose filter conditions are exactly
  one `episode.unwatched=1` (sort and limit don't count as conditions). Not flagged: `episode.unwatched=1` combined
  with any other condition (owner's "Unfinished Series" and "Limited Series" do this and evaluate in ≤0.24s).
- **Library size gate:** flag only when the library holds more than 20,000 episodes. The scan cost grows with the
  episode count (120k episodes: 3.3s count-only when idle, 8-11s during a run). Builder's call how to read the count
  cheaply (section `leafCount` / `totalSize` for type=4, or similar).
- **When:** each live run and dry run, read-only, after delivery or wherever the run already lists the library's
  collections. A failure to read is logged and skipped, never fails the run.
- **Output:**
  - a run stat (e.g. `slow_smart_collections`: list of `{library, collection, rule}`), rendered as a callout on the
    run page;
  - one owner notification, not repeated every night for the same collection (follow the existing
    `notifications.py` pattern of reading the newest run's stats);
  - message text (follow `.claude/rules/writing.md`): what is slow and by roughly how much, then what to do: in Plex,
    change the rule "Episode Unwatched" to "Unwatched Episodes" (Plex Web's own labels, read from the section's
    filter metadata); if Kometa made it, change `episode_unplayed` to `unplayed_episodes` there, or Kometa will put
    it back.
- **Docs:** a "Runs are slow on a big TV library" entry in `docs/guides/troubleshooting.md` (one home for the
  explanation; the callout links to it).

## Decided during the build

- Only libraries some row targets are reported (`ctx.delivery_sections`): a slow rule in a library Shortlist never
  writes to costs a run nothing (release review, 2026-12-03).
- The check runs after collection ordering, only on runs with people (a privacy sync skips it). A failed read
  leaves the stat unwritten, so the last finding stays up; an empty list clears the card.
- The card id is built from the flagged ratingKeys, so a dismissal holds until a different collection is flagged.

## Left to the builder

Where exactly in the run the check sits, the stat key name, how the section episode count is read, notification
de-duplication details, and the callout's placement on the run page. Tests first; a fixture of a real collection
listing with `content` URIs is required (plex-safety rule 11): record one from the owner's server read-only.
