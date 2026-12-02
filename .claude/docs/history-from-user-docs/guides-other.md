# History and internals cut from the other guides

Moved out of user docs (owner decision). One entry per item, with its source page.

## guides/schedules.md

- Schedule list lives under Jobs, not its own nav entry: "what background work exists" and "when does it run" are two views of one thing; as separate pages every job was listed twice and neither answered a whole question. `/schedule` still redirects to Jobs.
- Sync watch history reads everything, not only what changed: that catches a series marked watched by hand, because Plex can leave a show's own date behind when its episodes move, so a "what's new" read sorts it out of view. Measured on the maintainer's 47-user server: 27.4s against 27.3s, because Plex sends a whole page either way.
- Sweeping a library that has disappeared from the server runs weekly, not nightly: it acts on a single answer from Plex about everybody at once.
- Privacy sync is "the cheapest safety net against drift" and "can only ever make your server more private".
- Check and fix rows on Plex is on by default because drift is the failure nobody notices; it is the only schedule that can be Off because it writes corrections, and Off means off, not "fall back to the default" as every other blank cron does.
- Setting keys named in the guide: `rows.visibility_cron`, `themes.rotate_cron`.
- On upgrade, existing rows kept whatever the old global schedule was; new rows default to nightly at 03:30.
- A typo in a custom schedule cannot leave you on the built-in default, because nothing saves until it parses.

## guides/interface.md

- Legacy addresses `/sharing`, `/logs`, `/jobs` redirect to Privacy and Activity; `/jobs` and `/logs` open the matching Activity tab.
- Disabled users see nothing: the setting used to be in Settings, Advanced; it moved to the Privacy page Policy panel.
- Privacy enforcement panel comes from the last run's own measurement, so it stays visible when plex.tv is down. The page reports only what it read and claims nothing about the Collections tab or Related shelves.
- A run recorded by an older version reads "Not fully measured" because it did not record those accounts.
- Two kinds of line reach only the container log, not the run log: `PMS SLOW` timings and anything logged after the log level is changed mid-run (which ends the capture for that run).
- Failed jobs are retried with backoff.
- Log download: "stripped server-side ... so it's safe to share" was wrong (nicknames are not masked); see troubleshooting.md.
- Delivery history cleared before delivery records were kept separately cannot be restored from saved recommendations.
- Change log kept defaults to Forever because it is the only lasting answer to "what changed on whose account".
- Why the dashboard is windowed: each night would add about 60 picks per person that can no longer be credited, so an all-time count could only sink and would measure how long Shortlist has been installed.
- Maintainer's own server: of 158 series picks credited as watched, only 21 had been finished and 31 were a single episode (owner of this data point: reference/concepts.md).
- Why Who's watching shows counts and sorts on watched: at these sample sizes a percentage is noise (a person with 1/31 ranked above 3/103), and ranking on finished would bury every TV row under every movie row.
- Deleting a row's history: the server recomputes what is eligible rather than trusting the request.
- Mobile trace navigation keeps the chosen heading below the sticky controls and moves focus to it; Seed blocked toast after Don't seed.
- Settings keeps all forms mounted, so switching sections preserves unfinished edits.

## guides/ai.md

- "In testing" the AI web-search source was a strong extra source for titles the TMDB lists don't return; Exa vs SearXNG "both measured end-to-end against the same watch history"; SearXNG "also faster" in testing with a cheaper AI call.
- SearXNG test instance: one search returned 20 results from Google while Brave rate-limited and DuckDuckGo and Startpage served CAPTCHAs.
- Four reasons for an external backend (design pitch): works with local models, results independent of provider, predictable cost, one clear choice so a title is never searched or billed twice.
- Setting key named in the guide: `themes.rotate_cron`.
- Upgrade behaviour: every AI row starts on Keep the same theme; the row-change controls start at the previous behaviour.

## guides/troubleshooting.md

- Older redirect message wording: "the address you saved answered with a redirect".
- Earlier Shortlist versions joined the exclusion to a person's own restriction in a way Plex ignores; fixed by updating.
- Every collection is labeled at creation in one step, so a collection that can't be labeled is deleted rather than left as an orphan.
- A restore still waiting a day later is dropped rather than applied by whatever restarts the container next.

## guides/people-and-sharing.md

- plex.tv's user list leaves the owner out, so Shortlist adds the owner itself; Sync from Plex also picks up the owner row on an install that predates it.
- Accessibility: person tabs keep their own links and move with arrow, Home and End keys; All users menu closes with Escape or an outside click.
- Left-alone accounts: the hiding entry for a limited shared row stays because it is the only thing keeping that row from people not picked.
- Departed-user sweep limits: both an empty roster and a more-than-half vanish are far more likely a truncated plex.tv response than a real mass departure.
- Profiled accounts: before the per-run check existed these were not detected.

## guides/assistant-access.md

- Existing connections kept their previous permissions until the owner chose a role; they show "Existing access"; the change is guarded by the connection revision; historical provider-call allowance and usage stay recorded; older grants keep their previous run and lifetime allowance rules; OAuth tokens keep their issued scope ceiling.
- Manage Shortlist resolves current service endpoints when a tool runs; a removed service is unavailable and a changed URL invalidates an action pinned to the old address.
- Assistant-facing setup detail (now in reference/assistant.md): `shortlist_get_setup_status`, `ready: null` with `blocked_by: "missing_permission"`, `shortlist_start_connection` for `tmdb`, `shortlist_plan_maintenance` with `people.sync` and `setup.complete`, the installation timezone, `shortlist_plan_people` with `up_next_theme_id`, `shortlist_plan_setup`, idempotency key, `ai_paused`.
- Report fields (now in reference/assistant.md): `selected_row_ids`, `affected_row_ids`, `row_ids` alias, `no_picks`, `reason_code`, `privacy_warnings`.
- Hosted flow: authorization code with S256 PKCE and rotating refresh credentials; the protocol, discovery, registration and consent flows have automated and SDK-level tests.
