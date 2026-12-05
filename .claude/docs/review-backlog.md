# Full-repo review backlog

Findings from the nine-reviewer pre-`beta.8` sweep (July 2026) and every review since. This file is the
worklist. Section order: OPEN (unfixed, each judged on its own), then LEFT ON PURPOSE (owner decisions and
accepted risks; do not "fix" without asking). A fixed finding is deleted from here; its commit is the record.
Before fixing something that looks familiar, search the history: `git log -S '<phrase>' -- .claude/docs/review-backlog.md`
(the full closed record up to 2026-12-03 is `git show 0e5a1eb0:.claude/docs/review-backlog.md`).

---

## OPEN

**Dependabot lock workflow (Architecture Review 2026-12-06):**

- LOW: a `ci.yml` run on a Dependabot branch that Dependabot did not start (the `workflow_dispatch` from
  `dependabot-lock.yml`, or the owner pushing to the branch) is assumed to get the normal Actions secrets, so
  the `coverage` job holds `CODECOV_TOKEN` while the bumped dependency's code runs in the test shards. The
  shards reach it only through the coverage artifact, so the worst case is a fake coverage upload. Fix: skip
  the Codecov upload when the ref is not `dev`.
- LOW: re-running an old `dependabot-lock.yml` run after the branch has moved resolves the lock from that run's
  original commit and writes it onto the current head. It fails loudly, at CI's lock check on the run it then
  starts. Fix: read the head first and stop unless it is `$GITHUB_SHA` or a commit whose only parent is.

**Chosen Overseerr accounts (#181, Architecture Review 2026-11-08):**

- MED: `users.seerr_user_id` stores a bare Overseerr id, so if Overseerr is reinstalled or reset and gives
  the ids out again, one person's requests land in another person's private row. Example: Kid is given
  local account 7, Overseerr is rebuilt, and 7 is now Sarah's Plex account. The chosen id beats the
  account's own Plex link, so Sarah's own row loses those titles. Fix: store something that identifies the
  account when it is chosen (its `createdAt`, plexId and username), and at run time treat a mismatch as
  "not chosen" plus a ledger problem. Deferred because it needs an Overseerr read on save and a second
  column, against a rare cause.
- LOW: `PATCH /api/users/{id}` writes no `events` row for any field, and this was already true before #181.
  The new release of a departed person's account is only logged. Rule 10 wants "who took which account
  from whom" answerable from Activity.
- LOW: one account's requests can split across two private rows with no warning (`requests_row.py:421-427`).
  Example: Sarah is handed account 12 and Ben's `requested_by_tag` is `12-x`: live Overseerr requests go to
  Sarah, tag-only ones to Ben. Both settings are the owner's, so not a silent guess. Fix: in `_add_tagged`,
  treat a `requested_by_tag` whose number is a chosen account as ambiguous and report it.
- LOW: the comment at `requests_row.py:422-423` says an owner-typed `12-sarah` always means that person; the
  Request-as account check now runs first. Add "except the Request-as account (above)".

**Dependency advisories (build-time only, never in the image):**

- `braces`: no patched release yet (latest is 3.0.3). Re-run `pnpm -C web audit` and bump when one ships.

**Engine tuning:**

- The engine's scoring constants are reasoned, not measured. First real `scripts/replay_eval.py` run (2026-10-11,
  production, 46 people, 230 held-out watches, baseline vs `recency=0.8`): candidate recall 0.23, hit@row_size
  0.02 → 0.03, MRR 0.014 → 0.016, better/worse/same 22/17/191 — 56% agreement, below the 70% the sample needs, so
  noise. That run had only TMDB similar on and no AI, and half its 230 cases were not discoveries (99 shows
  already started, 17 rewatches); the replay now keeps discoveries only and runs every configured source.
- #152 AI-search credit, settled 2026-10-11 (replays of 46 held-out discoveries per setup, final code):
  Exa + Claude and Exa + local model keep `scaled:0.7` (no hit loss, AI share ~2x). SearXNG + Claude keeps it
  (0/0: 5/5/5 hits, share 3% -> 6%). Native search is NOT credited (f630ae88): every scale cost 2 of 6 hits.
  Live, fresh rows: the canary account 0 of 120 AI titles before, 35 of 240 after. Still open, low priority:
  - With the opt-in history mix (6/6) credit costs about 1-2 hits on every setup (Exa+Claude 15 -> 13,
    SearXNG+Claude 5 -> 4, Exa+llama 4 -> 1). The 3x-sample local check was stopped unfinished. If it
    matters, try crediting history seeds at a lower scale than recent ones and replay.
  - `replay.py` gathers with "full", so its headline `in_row` is "full"; read `by_mode["scaled:0.7"]`.

**Future watch dates (#162 leftovers, 2026-10-25):**

- Every PMS reader now treats a stamp more than a day ahead as unknown (`_watch_stamp`), but `build_seeds`
  (`history.py`, `newest = max(...)`) still trusts whatever it is given. A future `source_viewed_at` or
  `watch_events.viewed_at` stored BEFORE the fix is never rewritten, and a new reader that skips `_watch_stamp`
  reopens #162. A guard there needs a `now` passed in (the engine reads no clock).
- The cutoff is this host's clock, not the PMS's. A Shortlist host more than a day behind its PMS would read
  every fresh watch as undated, silently. A once-per-read warning with the rejected count would make it visible.

**Test and structure leftovers:**

- A full run reports two unclosed loopback sockets from `test_assistant_mcp_tool_matrix.py`; they do not
  reproduce when the file runs alone, nor beside `test_assistant_mcp.py` with tracemalloc on (2026-10-11).
  Candidate, unconfirmed: `_wire_app` (~line 249) binds sockets that only `stop()` inside the `try` closes, so
  a raise in `create_app`/`start()`/`wait_until_up` before the `try` leaks them.
- Every `TestPlexRatingsEndToEnd` test in `test_engine_vs_fake.py` costs ~10.3s. Profiled 2026-10-11: setup is
  ~0.75s; the rest is `engine_run` itself — ~460 HTTP round trips to the fakes, mostly plexapi lazily reloading
  items (`plexapi/base.py __getattribute__`, 7.4s). A shared fixture cannot help (each test runs the engine with
  its own ratings). Cutting it means fewer per-item reloads in the engine (a product change, and it would speed
  real runs too) or a smaller fake library.

---

## LEFT ON PURPOSE

Owner decisions and accepted risks. Do not change these without asking.

- Excludes for switched-off people and the owner stay in every share filter. A recorded departure is the only
  trigger that prunes one. (2026-10-02)
- The `jobs` table is not pruned. It is small, and a blind prune would break transfer-undo and the
  failed-jobs alert. (2026-10-02)
- A person with history in only one media type keeps a short carried row in the other library. (2026-10-02)
- Six job rows written before the stale-error fix keep their old error text. (2026-10-02)
- A Plex collection write that outlasts the 150s read timeout still completes on the server (worst seen 186.6s
  under load from another tool), so the retry repeats a write that already landed. The owner chose to move the
  row run's start time rather than change the timeout (2026-10-02).
- The maintainer's LAN IP, hostname and account names stay in git history; no history rewrite (owner, 2026-10-10).
- The ~20 other `display_name || username`-like copies in the web app are not identical to `personName` (they
  fall back to slug, nickname, a looked-up name or JSX); not a defect.
- A person's rows sharing titles is accepted (2026-09-23).
- `ARR_STATUS_LABELS` keeps "Not monitored", Sonarr/Radarr's own word: matching the Arr's vocabulary is how the
  owner finds the toggle there.
- Migrations `0063` and `0065` bind a `datetime` to SQLite, which Python 3.12 warns about (17 warnings in
  `test_migrations.py`). The files are frozen (`frozen_migrations.txt`); the value they write is correct.
- Pages are titled "Users" while body copy says "person/people": "Users" is the page's name.
- ~25 arbitrary font sizes (`text-[13px]` and others) sit outside the Tailwind scale; a design call, not a defect.
- Fixture caveats that are stated in the files themselves: `pms_watched_shows.xml.txt`'s `lastViewedAt` values
  are invented, the seven `curator_*` LLM replies are hand-written, and the four share-filter/collection
  measurement logs need live writes to re-check.
- Job-catalogue copy lives in `services/jobs.py`, not the SPA; a copy pass over `web/` alone will miss it.
- The two sections below: an unobserved race, and an accepted data gap.


## LEFT ON PURPOSE — every pick vanishing before a create fails the person (2026-09-13, 2026-09-18)

**The race is unchanged and still self-heals; what changed is that it now says so.** 2026-09-18:
`_create_labelled_collection` raises a message naming the person, the row, the library and the pick
count when `picks and not items and vanished`, instead of letting plexapi answer
`BadRequest('Must include items to add when creating new collection')` — which named none of them and
cost a full investigation to place. Behaviour is deliberately identical: that person's row is not built
tonight and the next run rebuilds it.

The gate includes `vanished` on purpose. An earlier attempt at this fired on an empty `items` alone and
broke 25 tests: "no items and nothing vanished" is a different situation that must keep its behaviour.

Still NOT done, and deliberately: making the delivery actually succeed. That needs the picks resolved
BEFORE the repair's delete, per the reverted attempt below, and the race has never been observed —
see the evidence in the original note.

Found auditing #119, LOW, pre-existing. **Never observed on a large production server:** 0 in 7 days of logs, and 0 vanished
picks in run history back to 2026-07-24 (checked 2026-09-13). Leave it unless it is ever seen. If every pick for a library is deleted from Plex in the seconds
between curation and `_create_labelled_collection`'s `fetch_items`, `create_collection(section, title,
[])` reaches plexapi's `Collection._create`, which raises `BadRequest('Must include items…')` before
any request. It is not transient, so the person's delivery fails that night and heals the next.

A fix was tried and reverted in the same session: returning "nothing created" made the
refuses-every-add repair delete the broken row, create nothing, and report success with a ledger entry
still naming the deleted ratingKey, and made the run page show a row that was never created. A correct
fix has to resolve the picks BEFORE the repair's delete, and keep the breakdown out of the run record.


---

## LEFT ON PURPOSE — shared rows delivered before the `media_type` fix can never be credited

**Status: accepted, not fixed. Verified on a large production server 2026-08-24.**

`RunSharedRow.picks` is a JSON blob, and `_shared_key` refuses to guess a title's type when the blob
carries no `media_type` — correctly, because TMDB ids are namespaced per type and matching on the id
alone would credit the wrong title. `_pick_dicts` now writes `media_type` on every pick, but the rows
already in the database were written before it did.

On a large production server every `run_shared_rows` row up to and including run 25 (2026-08-23) carries
`media_type: None` for every pick. The effect is measurable: one person played The Bear at
2026-08-23 19:41, the play is in the scan and resolves to `(136315, "show")`, run 25's shared row
contains The Bear — and `shared_credits` returns **0**, because the row's key pool was built from
picks with no type.

Not backfilled, and mostly not backfillABLE. Measured on a large production server across all twelve stored shared rows:
runs 1-23 carry neither `tmdb_id` nor `rating_key` on any pick — their blobs hold only
`title/year/rank/rating/reason/seed_title/sources/affinity`, so there is no id to join on by any
route, and no migration can invent one. Only run 25 carries a `rating_key` (all 80 picks), and its
type could in principle be recovered through `tmdb_by_rating_key`. That is one day of one row on one
server, against a data migration on a live database. From the first run on the fixed build onward the
rows key correctly, so this decays to nothing on its own.

What it means for anyone reading the dashboard in the meantime: shared-row watch counts start from
the first run after the upgrade, not from the row's whole history.
