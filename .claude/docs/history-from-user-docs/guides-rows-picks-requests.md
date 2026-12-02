# Cut from user docs: guides/rows, picks, requests

Design history, internals and maintainer-server measurements removed from `docs/guides/rows.md`,
`docs/guides/rows/*`, `docs/guides/picks.md` and `docs/guides/requests.md` during the writing cleanup
(see `.claude/rules/writing.md`). One entry per item, with its source page.

## rows.md

- Switch dialog is always computed from the row as opened (or as its template filled it in) plus hand
  changes, never from the kind switched to a moment ago, so switching back restores the row and a
  setting changed only after switching goes back with it. Seasonal is the exception: it makes the
  current row seasonal, filled the same way. (rows.md, "You can switch a row's kind")
- "the editor shows that the same way it does today" on the per-person name clash refusal. (rows.md)
- Global "How many recent watches to match" stops at 5 while a row can go down to 1, because narrowing
  to one watch is a choice for one row, not for every row. (rows.md, end of "Naming a row")
- Maintenance note: Fresh finds and Movie night don't wait for a new watch before their nightly and
  weekly cadence can apply. (rows.md, "Starting from a template")

## rows/what-goes-in.md

- Take turns cycles rather than picking at random because a random pick can repeat and a repeat looks
  like a stopped row. Two people's rows cycle out of step so a whole server doesn't rebuild the same
  night.
- A row whose title claims a recent watch can't lag behind it: at the usual pace it would name last
  week's film for a week after the person moved on. That is why `{top_seed}` and take-turns rows
  rebuild nightly.
- Candidates are gathered once per run however often a row refreshes, so nightly refresh adds no AI
  cost.
- "A Movies library and a TV library are built the same way they always were" and "has the same limit it
  always did" (history phrasing).
- Plex itself only sorts a collection by release date, alphabetically or by a custom order, so every
  Shortlist order is delivered as the custom order. Newest released and Just added are applied while
  the row is written (free). Shuffled and Taking turns cost one Plex write per title out of place.
- Fallback to TMDB for the whole ordering avoids sorting half a row on one rating scale and half on
  another.

## rows/seasonal.md

- Template ignores release dates because seasonal favourites are mostly old: on a real server the
  Christmas films people watched had a median release year of 2008.
- TMDB tags few shows per season: on a 5,000-show library, 13 for Christmas and 2 for Halloween.
- Overlap rules: season coming up next wins; full-month seasons use the month's last day for the
  comparison; a dated occasion wins a tie with a full-month season; an earlier occasion can take over a
  monthly spotlight.
- Moving a showing season's day, earlier or later, by no more than its days before plus days after
  keeps its row on screen; the row is rebuilt for the new day at the next run.
- TMDB list read failure: the run marks a person failed only if every row they had to build that night
  was left with nothing to build from.
- Regional holiday names show no region because the name appears in Plex row titles.
- "Show all" reveals choices beyond the first six; a failed Add keeps its message beside the choice
  with a retry (UI behaviour, removed as restating the UI).

## rows/placement.md

- Settings → Row placement used to also hold a per-library default, a second place to set the same
  thing that disagreed with the engine about its own "Wherever Plex puts them" option.
- Float positions: Plex stores each shelf row's position as a decimal and "after X" takes the midpoint.
  About 50 halvings exhaust double precision, after which Plex accepts every move and applies none.
  Only "to the very top" and "after the current last row" never halve. The top insert is unusable
  because a library's built-in row (Recently Added) can hold the lowest number and refuses to move, so
  everything sent above lands on its number: one rebuild done that way collapsed 72 rows onto one
  value. Shortlist builds from the bottom, sending each wanted row to the end in turn, and the shelf
  ends with positions 1000 apart, which also repairs a collapsed library. (plex-safety rule 4 covers
  the position exception.)
- Edge case: on a run where Shortlist can't match an existing collection back to its row (a
  `{top_seed}` row that produced no picks), the row keeps its own Home flag for that run. It stays off
  the Recommended shelf and is visible only to its person.
- Agregarr: the original `agregarr/agregarr` re-promotes every collection with Plex's defaults onto
  the owner's Home. Shortlist clears that flag every run, so the gap is as long as the time between
  runs.
- Poster note: generated images are cached, so posters don't slow a run or cost per user.

## picks.md

- Watched-set read: Shortlist reads the library as that user with the per-user access key Plex mints
  for each share and counts any play count above zero. Plex's playback-history feed reports plays only
  and stops near the most recent 200: on one real server it saw about 1,000 watched titles where the
  full library read found about 13,000. Full account lives in reference/concepts.md "Watched titles".
- Hold for inactive viewers: the ceiling is not a freeze (the row rebuilds at that age however quiet the
  person is). A changed titles-deciding setting (including a block) and a moved `{top_seed}` seed also
  end a hold. `/api/support/row-schedule` names rows where a hold has no effect and reports the ceiling
  beside the cadence. A hold saves Plex writes, not AI cost, because candidate gathering happens before
  the rebuild decision on every path.
- Recent releases: at the far left a 40-year-old title scores about 32% higher than an equally good
  one from this year, and no title is boosted by more than 50%. Age-blind (0) isn't neutral: a library
  holds decades of catalogue against a trickle of new releases, so a ranker with no opinion inherits
  that skew. The 0.5 default applies to existing servers too: upgrading shifted each row toward newer
  titles on its next rebuild night, staggered by cadence. Recent releases is not the rebuild cadence.
- "Any row can override" examples (Trakt-only "What to watch next", AI-only "Hidden gems" on 4K, "New
  & notable" with the dial up), and the Rows list showing overrides on cards.
- Blocking: a shared row is public, so a person's block would otherwise become a server-wide edit nobody
  else can see or undo; shared rows have their own server-wide list (`blocked_shared_seeds`).
- Rating trace line: runs from before v1.2.1 don't carry it and show only the dropped titles.
- Heading renamed "Blocking a seed" to "Blocking a watch" (glossary: no "seed" in user text).

## requests.md

- All three request apps share one API (`/api/v1`), verified against Seerr 3.4.1.
- Sonarr's other monitor options aren't offered: on a show the server doesn't have yet, Future,
  Existing and Recent each monitor nothing, which Add unmonitored already says.
- "Update as soon as a request lands" was switched on for existing requests rows on upgrade.
- Your requests removal cost: each run costs one collections listing per library per person with an
  empty row, to check there is nothing left to remove.
- Posters come from TMDB's image CDN (`image.tmdb.org`), the only third-party asset the web UI fetches.
- Titles queued before Shortlist stored synopses (or posters) show none until a run re-surfaces them.
- Request-as-a-person: a wanted title usually has several wanters while an Overseerr request has one
  requester, so a chosen person goes on everything.
- Language bars: ranking itself is untouched; the higher bar thins the middle rather than excluding a
  language.
- Per-run request cap stays server-wide to stop a library ballooning; rating source and MDBList key are
  one account in one place.
- Rejected/Delete wording "without slamming the door"; "It is cautious by design."
