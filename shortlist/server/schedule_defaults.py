"""The schedule constants other modules read.

Imports nothing from the project, so `settings_store` and `notifications` can use these without loading
the scheduler and APScheduler.
"""

from __future__ import annotations

#: One event per scheduled job APScheduler skipped for starting later than its grace. Read by the bell.
SCHEDULE_MISSED_SCOPE = "schedule.missed"

#: One event per scheduled run or job that could not be started at all. Read by the bell.
SCHEDULE_FAILED_SCOPE = "schedule.failed"

#: The built-in cron for each schedulable settings key, and the ONLY place each of these expressions
#: is written down — `settings_store.DEFAULTS` derives its blank placeholders from this dict. Keeping a
#: second copy beside the settings defaults is what let the drift check be documented as off-by-default
#: for months while running nightly.
#:
#: A BLANK setting means "use this" for every key here except those in `scheduler._OFF_ABLE`, whose blank
#: genuinely means off — which is why the Schedule view must show the EFFECTIVE cron rather than the stored one.
#: Reading the raw setting made a backup that runs nightly at 03:00 appear under "Not scheduled".
DEFAULT_CRONS: dict[str, str] = {
    # 04:17 local daily — a quiet hour, offset off the top of the hour.
    "sync.watch_cron": "17 4 * * *",
    # 04:47 — 30 min after the watch sync so the two don't overlap.
    "sync.users_cron": "47 4 * * *",
    # 03:00 — before any syncs or row runs.
    "backup.cron": "0 3 * * *",
    # Every 30 minutes. It reads the plex.tv account list itself, so this is the longest an account newly
    # shared with the server can see everyone's rows in the Collections tab when `services/people/new_accounts.py`
    # does not notice it joining. Only ever makes the server MORE private; a clean pass takes ~20s and
    # writes nothing (measured on a 48-account server: 320 passes in a week, 2 filter writes).
    "privacy.sync_cron": "*/30 * * * *",
    # 00:00 exactly, and deliberately NOT offset off the hour like the others: this is the one
    # schedule whose whole meaning is "the day changed" (issue #102). A row set to Mondays that
    # turned over at 00:17 would be wrong for the first seventeen minutes of every day it owns, and
    # a Sunday row would linger into Monday — the thing the screen promises is the calendar day.
    "rows.visibility_cron": "0 0 * * *",
    # 05:45 — after the rows build (03:30) and the syncs, so it checks the state those actually left
    # behind. Still turn-off-able: clearing the box stores "", which
    # keeps it off rather than falling back to this (`scheduler._OFF_ABLE`).
    "sync.check_cron": "45 5 * * *",
    # 06:15 — last of the night, after every other schedule has finished writing runs and events, so
    # the retention pass trims a settled database rather than one still being appended to.
    "maintenance.prune_cron": "15 6 * * *",
    # Once a day. Rows have their own crons and read the theme the DB holds, so when this fires is not
    # load-bearing for a row's build: one that builds before it simply uses the theme it already has. The job
    # itself judges "due" on the calendar day (UTC), so firing any time on the day gives the same answer.
    "themes.rotate_cron": "30 1 * * *",
    # Often enough that a title added to a Watchlist in the evening is asked for that evening. The job does
    # nothing unless a row or watchlist requests need it.
    "watchlists.read_cron": "10,40 * * * *",
    # Daily at 02:00, before the night's row builds, so the clips are matched in Plex before a row lists them.
    "trailers.prepare_cron": "0 2 * * *",
    # Daily at 06:00: after the night's runs have filled each person's pool, and before the 06:15 prune. It
    # sends only on the chosen day.
    "email.send_cron": "0 6 * * *",
    # Monday morning, after the night's rows have built.
    "rows.suggest_cron": "0 6 * * 1",
    # Every 6 hours, offset from the other schedules. Live events keep the library copy current; this catches
    # what they missed (the reader lists a library in full once a day).
    "library.index_cron": "25 */6 * * *",
}
