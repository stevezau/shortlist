"""Every kind of job there is: what it is called, how it retries and whether it writes to Plex. Declarations only."""

from __future__ import annotations

from dataclasses import dataclass

# `notify.send` is the exception, because it reaches a THIRD PARTY. Plex is on the same LAN and comes
# back in minutes; Discord, Slack or a home-automation box can be unreachable for hours, and the
# shared schedule at the default 3 attempts gives up after 5.5 minutes — long before the channel is
# back, on the one job whose entire purpose is to reach somebody. This spans ~4.6 hours instead. When
# it finally does give up, the `failed` state raises the existing `_failed_jobs` alert in the bell, so
# the news is not lost — it falls back to the channel that cannot be broken by the thing that broke.
#
# The `+ 1` is not padding. A job waits between attempts, so N waits need N+1 attempts: `_finish`
# retires the job the moment `attempts == max_attempts`, and `_claim` charges wait `schedule[n-1]`
# before attempt n. Sized as `len(...)` the last and longest entry is never reached, which quietly
# made this 1.6 hours while every comment and the Jobs page description said 4.6.
NOTIFY_BACKOFF_S = (60, 300, 1800, 3600, 10800)


NOTIFY_ATTEMPTS = len(NOTIFY_BACKOFF_S) + 1


# `run.promote` is queued at boot, and after a host reboot Plex can be many minutes behind Shortlist. Until it
# succeeds the rows stay hidden, so it keeps trying for about two hours. Attempts are sized as for notify.
RUN_PROMOTE_BACKOFF_S = (30, 60, 120, 300, 600, *([900] * 7))
RUN_PROMOTE_ATTEMPTS = len(RUN_PROMOTE_BACKOFF_S) + 1


# `requests.card_text` is queued only by a change of language, so once it gives up the cards stay in the old one. It
# keeps trying for about four and a half hours of a TMDB outage. Attempts are sized as for notify.
CARD_TEXT_BACKOFF_S = (30, 300, 1800, 3600, 10800)
CARD_TEXT_ATTEMPTS = len(CARD_TEXT_BACKOFF_S) + 1


@dataclass(frozen=True)
class JobKind:
    """What a job kind IS, for the Jobs page — the catalogue an operator browses.

    Kept here rather than in the SPA so the labels, the descriptions and (critically) the `manual`
    allow-list have one definition. A kind the UI can name but the API refuses to run, or vice
    versa, is exactly the drift this avoids.
    """

    kind: str
    label: str
    description: str
    manual: bool  # may the UI trigger it from a button?
    # Does this kind WRITE to Plex or plex.tv? The load-bearing flag on this dataclass.
    #
    # Share-filter writes are read-modify-write MERGES (plex-safety rule 3): two of them running at
    # once both read the same "before" and the second silently drops the first's excludes — the bug
    # class the mutation audit in jobs-and-runs-design.md tracks. Writers therefore take an exclusive lock
    # that engine runs also hold; read-only kinds run concurrently up to `jobs.max_parallel_readonly`.
    #
    # The default is the safe side: a kind that doesn't set it counts as a writer and takes the lock. Say
    # False only for a kind that never writes.
    writes_plex: bool = True
    schedule_job_id: str | None = None  # APScheduler id, when this kind runs on a timer
    # The settings key holding this kind's cron, so the Schedule view can edit it without a
    # hard-coded map from kind to key. Blank when the kind has no schedule at all.
    schedule_setting: str = ""
    # Can the schedule be switched off (a blank cron means off, not "use the default")? Must agree with
    # `scheduler._OFF_ABLE`, which is what acts on it.
    schedule_optional: bool = False
    # Does the handler honour `{"dry_run": true}` and change nothing? `POST /api/system/jobs` refuses a dry
    # run of a kind without it, so only the manual kinds need to set it.
    supports_dry_run: bool = False
    trigger: str = ""  # what causes it, for the kinds no button can start
    # Runs as a step of `assistant.converge` and is no longer queued on its own, so the catalogue lists it only
    # while the history still holds jobs of it (they need its label, and a failed one its card).
    step_only: bool = False
    # Queued so often that a SUCCESSFUL one carries no news. Measured on a 46-user server: 165
    # `watch.reconcile` in 24 hours, 84% of every job queued — enough to own all five slots of the
    # header's "Recent" list permanently, so a privacy sync or a nightly run was never visible
    # there, and to pop a success toast every nine minutes for something nobody asked for.
    #
    # Suppresses nothing on its own: it only makes a kind eligible for `exclude_routine` on
    # `GET /jobs`, which the header's activity poll passes and the Jobs page does not. A FAILURE is
    # never routine and is never dropped — a reconcile that fails is the only thing that would say a
    # partial watch went uncredited.
    routine: bool = False
    # This kind's own retry schedule, when the shared `_BACKOFF_S` is wrong for it. Empty means the
    # shared one. Per-kind because how long to keep trying is a property of what is being called, not
    # of the queue: see `NOTIFY_BACKOFF_S`.
    backoff_s: tuple[int, ...] = ()
    # A kind whose every run redoes the whole job, so a later success means an earlier failure is repaired
    # and no longer worth an error card. Not true of per-target kinds (a cleanup for one person).
    later_success_clears_failure: bool = False


# Every registered kind, in the order the Jobs page shows them. `manual` is a deliberate allow-list,
# NOT `_HANDLERS.keys()`: `user.cleanup` takes a slug and DELETES that person's rows, so it must never
# be runnable from a generic button. A `manual` kind is a converge-to-desired-state pass that is safe to
# press at any time.
CATALOG: tuple[JobKind, ...] = (
    JobKind(
        kind="sync.users",
        label="Sync people from Plex",
        description=(
            "Asks plex.tv who has access to your server and updates Shortlist's list of people to "
            "match. Someone new is added, and the share filter that hides other people's rows from them "
            "is written immediately. Someone who no longer has access is switched off and their rows "
            "are taken off Plex. Display names are refreshed from Tautulli if you have it connected, "
            "and a row on Plex under somebody's old name is renamed to match."
            "\n\nRuns at 04:47 by default. If half the people you share with seem to vanish at once, "
            "nobody is switched off and the sync records why it stopped. That is almost always a bad "
            "reply from plex.tv."
        ),
        manual=True,
        # A WRITER, despite the name. The handler calls `rename_after_nickname` inline, which renames
        # Shortlist collections on the PMS when someone's display name has drifted. Marking it
        # read-only let that rename land in the middle of a run — and the run matches collections by
        # rendered TITLE, so a rename mid-converge can make a live collection look orphaned (converge
        # deletes orphans) or make delivery build a second collection beside the renamed one.
        writes_plex=True,
        schedule_job_id="user-sync",
        schedule_setting="sync.users_cron",
    ),
    JobKind(
        kind="sync.history",
        label="Sync watch history",
        description=(
            "Reads what each person has watched from your Plex server. Recommendations and the "
            "dashboard's numbers are built from it. Nothing on Plex changes and nobody's rows move."
            "\n\nRuns at 04:17 by default and reads every watched title each time, because reading "
            "only recent changes misses series you marked as watched by hand. If Plex returns only "
            "part of a library, Shortlist adds what it found and removes nothing. A title you un-mark in "
            "Plex is cleared on the next sync. A library you remove from the server is cleared later, weekly "
            "by default."
        ),
        manual=True,
        writes_plex=False,  # "Nothing on Plex changes", as the description says
        schedule_job_id="watch-sync",
        schedule_setting="sync.watch_cron",
        # Every pass reads everything again, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="sync.check",
        label="Check and fix rows on Plex",
        description=(
            "Checks every collection Shortlist has put on your Plex server and fixes the ones in the "
            "wrong place: someone else's row on your own Home screen, a paused person's row that never "
            "came down, or rows that drifted to the bottom of a library's Recommended shelf. Run "
            "shows what it would change without touching anything. Fix makes those changes."
            "\n\nFix can also delete a collection, which you cannot undo. A collection labelled for "
            "somebody Shortlist no longer knows about can't be hidden from anyone, so removing it is "
            "the only way to clear it from your Collections tab. The nightly pass takes such a "
            "collection off the shelves and reports it. Only Fix deletes it."
            "\n\nRows fall out of step when a run doesn't finish, when the container restarts "
            "mid-write, or when someone is paused or disabled while their row is live."
            "\n\nRuns nightly at 05:45 by default, after the rows build and the privacy sync. Because "
            "it writes corrections to Plex unattended, you can switch it off completely: open this "
            "job and choose Off under Frequency. Run still works."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="sync-check",
        schedule_setting="sync.check_cron",
        schedule_optional=True,
    ),
    JobKind(
        kind="privacy.sync",
        label="Privacy sync",
        description=(
            "Updates the share filter on every Plex account you share with. The filter keeps other "
            "people's rows out of sight: each account is told to ignore the label Shortlist puts on "
            "everybody else's collections."
            "\n\nIt builds no rows and does not move rows on the Recommended shelf. It removes rows that Plex "
            "cannot hide, and takes rows off the Home screen that should not be there. For an account you told "
            "Shortlist to leave their sharing alone, it takes Shortlist's entries out of that account's filter."
            "\n\nRuns every 30 minutes by default, and as soon as Plex reports that someone joined your server. "
            "A pass that changes nothing is not listed under Recent."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="privacy-sync",
        schedule_setting="privacy.sync_cron",
        # A full pass from scratch, so the next clean one is the retry of a failed one. Every 30 minutes, a
        # short plex.tv outage would otherwise leave a failure card nothing can clear.
        later_success_clears_failure=True,
        trigger=(
            "Also runs when who should see what changes: someone is switched on or off, a row's "
            "audience changes, or a new account appears on your server."
        ),
    ),
    JobKind(
        kind="library.index",
        label="Index your libraries",
        description=(
            "Reads your film and TV libraries into a searchable copy that Shortlist keeps beside its database, "
            "with the IMDb, Rotten Tomatoes and TMDB ratings Plex holds for each title, and works out on this "
            "server which titles are alike. A library that has not changed is skipped for "
            "up to a day, and a run keeps the copy current as it goes. Nothing on Plex changes."
            "\n\nRuns every 6 hours by default, and when Shortlist connects to Plex again. A first read of a big "
            "library is done a few minutes at a time."
        ),
        manual=True,
        writes_plex=False,  # reads Plex, writes only its own library.db
        schedule_job_id="library-index",
        schedule_setting="library.index_cron",
        # Each pass redoes whatever is out of date, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="library.update",
        label="Update changed titles",
        description=(
            "Reads again the films and shows Plex said were added, changed or removed, so Shortlist's copy of "
            "your libraries stays current. Nothing on Plex changes."
        ),
        manual=False,
        writes_plex=False,  # reads Plex, writes only its own library.db
        trigger="Queued when Plex reports a film or show added, changed or removed.",
        routine=True,  # one per burst of changes; see JobKind.routine
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="watchlists.read",
        label="Read Plex Watchlists",
        description=(
            "Reads the Watchlist of everyone switched on. If Watchlist requests are on, it adds the titles your "
            "libraries don't have to Requests, and sends them if you chose that. No Watchlist is changed, and "
            "nothing on Plex changes."
            "\n\nRuns every 30 minutes by default, and with Plex Pass as soon as you or a Plex friend adds a title. "
            "It only runs while a row or watchlist requests need it."
        ),
        manual=True,
        writes_plex=False,  # reads Plex; writes the database and, when chosen, asks the download apps
        schedule_job_id="watchlists-read",
        schedule_setting="watchlists.read_cron",
        # Each pass reads every list again, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="trailers.choose",
        label="Choose titles to ask for",
        description=(
            "Has your AI pick titles for each person whose Titles to ask for row needs new ones. For a row that takes "
            "titles AI finds, the AI looks for them first. Make clips runs next."
            "\n\nRuns at 02:00 by default. With many people the AI can take half an hour, and up to 45 minutes more "
            "to look for titles. Without an AI, everyone gets their best matches, and a row that takes only titles AI "
            "finds gets nothing new."
        ),
        manual=True,
        writes_plex=False,  # local database only
        schedule_job_id="trailers-prepare",
        schedule_setting="trailers.prepare_cron",
        # Each pass looks at everyone again, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="trailers.prepare",
        label="Make clips",
        description=(
            "Fills each person's Titles to ask for row, adds the clips to your libraries and removes the ones no "
            "longer needed. In safe mode it only lists what it would do."
            "\n\nWhile the row is off, it only deletes clips Shortlist wrote."
        ),
        manual=False,
        writes_plex=True,
        trigger="Runs after Choose titles to ask for, and when you turn the Titles to ask for row off.",
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="trailers.remove",
        label="Remove clips",
        description=(
            "Takes away the clip of a film or show that has arrived, so Plex plays the real one."
            "\n\nQueued when a title lands in your libraries. There is nothing to schedule or run by hand."
        ),
        manual=False,
        writes_plex=True,
        trigger="Runs when a title with a clip lands in your libraries. Make clips also removes any this one missed.",
    ),
    JobKind(
        kind="trailers.unwatch",
        label="Reset a played clip",
        description=(
            "Plex counts someone who plays a clip as having watched the film or show it stands in for. "
            "This marks the clip unwatched for that person, so the real title does not arrive already watched. "
            "It leaves the title alone once your libraries have it, or if they had watched it before."
            "\n\nQueued when someone plays a clip. There is nothing to schedule or run by hand."
        ),
        manual=False,
        writes_plex=True,
        trigger=("Runs when a clip stops playing. Make clips also resets any play this one missed."),
    ),
    JobKind(
        kind="rows.suggest",
        label="Suggest changes to rows",
        description=(
            "Counts how many people play from each row and how long its titles have been the same, then offers "
            "changes on the Rows page. Nothing changes until you accept. With an AI provider set up it makes one "
            "small AI call to suggest a new row, sending row names and trending titles. Nothing on Plex changes."
            "\n\nRuns on Mondays at 06:00 by default. Switch it off under Settings, System."
        ),
        manual=True,
        writes_plex=False,  # local database only
        schedule_job_id="rows-suggest",
        schedule_setting="rows.suggest_cron",
        # Each check counts everything again, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="email.send",
        label="Send the picks email",
        description=(
            "Sends each chosen person a few titles from their rows, titles your libraries do not have, or both, when "
            "the email is on and due. Nothing on Plex changes, and in safe mode nothing is sent."
            "\n\nRuns daily at 06:00 by default, and sends on the schedule you chose under Settings, Requests, Email."
        ),
        manual=True,
        writes_plex=False,  # reads Plex and plex.tv; sends mail
        supports_dry_run=True,
        schedule_job_id="email-send",
        schedule_setting="email.send_cron",
    ),
    JobKind(
        kind="email.requests",
        label="Email people about their requests",
        description=(
            "Tells someone that their request for a title on their Watchlist came in, and again when it is ready to "
            "watch, if you chose those emails. Nothing on Plex changes, and in safe mode nothing is sent."
            "\n\nThere is nothing to schedule or run by hand."
        ),
        manual=False,
        writes_plex=False,  # reads Plex and plex.tv; sends mail
        later_success_clears_failure=True,  # each pass looks up everything still to be told
        routine=True,  # it starts again every minute while it waits
        trigger="Queued when someone adds a title to their Watchlist, and when one of those titles arrives.",
    ),
    JobKind(
        kind="rows.watchlist",
        label="Update From your watchlist rows",
        description=(
            "Builds the From your watchlist row again for the people a title has just arrived for."
            "\n\nThere is nothing to schedule or run by hand."
        ),
        manual=False,
        writes_plex=False,  # it starts a run, which does the writing
        routine=True,
        trigger="Queued when a title on someone's Watchlist arrives in your libraries.",
    ),
    JobKind(
        kind="backup.take",
        label="Back up the database",
        description=(
            "Copies Shortlist's database (your rows, settings, people and history) to /config/backups, "
            "where you can restore it from below. The oldest copies are deleted once there are more "
            "than the number you keep (10 by default). Nothing on Plex is touched."
            "\n\nRuns at 03:00 by default."
        ),
        manual=True,
        writes_plex=False,  # local filesystem only
        schedule_job_id="db-backup",
        schedule_setting="backup.cron",
        # Each backup is a whole copy, so the next good one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="watch.reconcile",
        label="Credit a finished playback",
        description=(
            "Works out what someone just watched from their row when they start or stop playing. It "
            "reads nothing from Plex and changes nothing there."
            "\n\nPlex only records finished titles, so a pick someone starts and gives up on leaves no "
            "trace in its history. This job saves that partial watch so it shows on your dashboard "
            "straight away."
            "\n\nQueued when someone starts or stops playing something. There is nothing to schedule or "
            "run by hand."
        ),
        manual=False,
        writes_plex=False,  # local database only
        routine=True,  # one per start or stop; see JobKind.routine
        trigger=(
            "Runs when someone starts or stops playing something. If it never runs (Shortlist restarted "
            "mid-playback, say), nothing is lost: the nightly watch-history sync reaches the same result."
        ),
    ),
    JobKind(
        kind="rows.watch_refresh",
        label="Note a finished title",
        description=(
            "Works out which rows are set to refresh when someone finishes what they just finished. It only "
            "reads from Plex."
            "\n\nThe rows themselves are updated a minute or so later, in a short run of their own."
        ),
        manual=False,
        writes_plex=False,
        routine=True,  # one per finished playback; see JobKind.routine
        trigger="Runs when someone finishes a film or an episode, if a row refreshes on that.",
    ),
    JobKind(
        kind="movie_night.end",
        label="Remove finished movie nights",
        description=(
            "Removes each movie night whose time is up, or with fewer than two of its people left, the same way "
            "deleting the row does."
        ),
        manual=True,
        writes_plex=False,  # deletes the row; the Plex removal is the queued change that follows
        later_success_clears_failure=True,
        trigger="Runs every 15 minutes while a movie night is due to be removed.",
    ),
    JobKind(
        kind="maintenance.prune",
        label="Clear out old records",
        description=(
            "Deletes Shortlist's old records so the database doesn't grow without limit: run history "
            "older than the “Runs kept” limit in Settings → System (three months by default), and "
            "expired saved lookups from TMDB and your libraries. It also deletes play history (the plays and "
            "playback sessions recorded for every account) older than six months, or the “Runs kept” limit "
            "if that is longer. Finished background jobs are cleared on the “Runs kept” limit, keeping the "
            "newest of each kind. Cached posters nothing has used lately are dropped too (30 days for text "
            "posters, 400 for AI ones); images you uploaded are kept. AI row themes people moved on from are "
            "deleted too, keeping each person's last six. Nothing on Plex changes."
            "\n\nIt never deletes the figures on your dashboard or the record of which collection "
            "belongs to whom. It also trims the change log to the “Change log kept” limit in the same "
            "place. That limit is Forever by default, so nothing there is deleted until you choose one."
            "\n\nRuns nightly at 06:15 by default, after everything else has finished writing."
        ),
        manual=True,
        writes_plex=False,  # local database only
        # Queued by the run service the moment a run's results are safely persisted. Running it
        # INSIDE that persist's transaction would let a failed bulk delete take the whole persist with
        # it — discarding the record of a run that had already written to Plex.
        schedule_job_id="maintenance-prune",
        schedule_setting="maintenance.prune_cron",
        trigger=(
            "Also runs after every row build. The timer covers servers whose rows have no schedule "
            "or are paused in Settings → System → Run speed, which have no builds to trigger it."
        ),
    ),
    JobKind(
        kind="requests.card_text",
        label="Translate the request cards",
        description=(
            "Rewrites the title, description and poster of the requests already listed after you change "
            "“Show titles in” in Settings → Requests → Which titles. It reads TMDB and changes nothing on Plex. "
            "It waits for a run in progress to finish."
        ),
        manual=False,
        writes_plex=False,  # TMDB reads and the local database
        backoff_s=CARD_TEXT_BACKOFF_S,
        later_success_clears_failure=True,
        trigger="Queued when you change “Show titles in” in Settings → Requests → Which titles.",
    ),
    JobKind(
        kind="themes.rotate",
        label="Pick new row themes",
        description=(
            "For every AI row set to Explore, gives each person a new theme when their current one has "
            "run its course, and writes the following theme a day early so you can look at it and change "
            "it. It asks your AI provider for a theme only when one is needed, and the tokens are counted "
            "against that row."
            "\n\nIt also makes a new list for each AI row that is due one."
            "\n\nIt also tops up an AI row's list once: when someone has watched most of the titles the AI "
            "named and their row has started filling with tag and genre matches, it asks the AI for about "
            "40 more titles for that theme and adds them. A theme is topped up once, ever; if the AI "
            "doesn't answer, the next pass tries again."
            "\n\nIt changes nothing on Plex. A row picks up its new theme the next time the row itself "
            "builds. While AI is paused for a row, its people keep the theme they have. If the AI is "
            "unreachable or TMDB has no key, they keep it too, the problem is listed under Activity, Errors, "
            "and the next pass tries again."
            "\n\nRuns once a day by default. How often a theme changes is set on each row, not here."
        ),
        manual=True,
        supports_dry_run=True,
        writes_plex=False,  # reads the libraries to see what the server holds; writes only Shortlist's database
        schedule_job_id="themes-rotate",
        schedule_setting="themes.rotate_cron",
        schedule_optional=True,
    ),
    JobKind(
        kind="user.cleanup",
        label="Remove a disabled person's rows",
        description=(
            "Deletes the Plex collections belonging to somebody who has been switched off, so their "
            "row stops sitting in your Collections tab. What Shortlist knows about them stays, so "
            "switching them back on builds their row again on the next run."
        ),
        manual=False,
        trigger=(
            "Queued when you switch somebody off, and when a people sync notices somebody no longer "
            "has access to your server."
        ),
    ),
    JobKind(
        kind="user.hide",
        label="Hide a paused person's rows",
        description=(
            "Takes a paused person's rows off every Plex shelf without deleting anything. The "
            "collection stays where it is, so un-pausing puts the same row straight back without a "
            "rebuild."
        ),
        manual=False,
        step_only=True,
        trigger="Queued when you pause somebody.",
    ),
    JobKind(
        kind="rows.visibility",
        label="Show and hide rows for today",
        description=(
            "Puts each row on the Plex shelves its day schedule and seasons ask for. A row on its day "
            "off is hidden and keeps its titles, so it comes back without a rebuild. A "
            "row between seasons is hidden the same way, and its next season is built fresh the night "
            "before it opens. Everybody's share filters are updated before anything is shown. If that "
            "fails, nothing appears."
            "\n\nIt also deletes a Shortlist row that no share filter can hide."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="rows-visibility",
        schedule_setting="rows.visibility_cron",
        trigger="Runs at midnight, and whenever you change which days or seasons a row appears in.",
    ),
    JobKind(
        kind="user.restore",
        label="Put an un-paused person's rows back",
        description=(
            "Puts an un-paused person's rows back on the shelves that pausing took them off. "
            "Everybody else's share filters are updated first. If that fails, nothing is put back, so "
            "a row never reappears before the filters that hide it from other people."
        ),
        manual=False,
        step_only=True,
        trigger="Queued when you un-pause somebody.",
    ),
    JobKind(
        kind="run.promote",
        label="Show rows a restart left hidden",
        description=(
            "Puts rows on Home that a run had built when Shortlist restarted. Everybody's share filters are "
            "updated first. If that fails, nothing is shown."
            "\n\nIt keeps trying for about two hours, in case Plex is still starting."
        ),
        manual=False,
        trigger="Queued when Shortlist starts after a run that was cut short before its rows were shown.",
        backoff_s=RUN_PROMOTE_BACKOFF_S,
    ),
    JobKind(
        kind="watching_account.transfer",
        label="Copy your watch history to your watching account",
        description=(
            "Makes your watching account's watch history match yours: the same films and episodes "
            "ticked off, and anything you are part-way through at the same point in Continue Watching. "
            "Anything watched on that account that you have not watched is un-ticked. Your own account "
            "is never written to."
            "\n\nOn a large library this is several thousand writes to Plex, so it runs in the "
            "background. The account's state is saved before the first write, so it can be put back "
            "exactly."
        ),
        manual=False,
        # A writer, and the only one here that can REMOVE watch history. It takes the exclusive Plex
        # lock like every other writer: a run converging collections while this rewrites thousands of
        # watch flags is exactly the overlap that lock exists for.
        writes_plex=True,
        trigger="Queued from the watching-account page when you copy your history across.",
    ),
    JobKind(
        kind="watching_account.undo",
        label="Undo a watch-history copy",
        description=(
            "Puts a watching account back exactly as it was before the copy, including rewatch counts "
            "and part-watched positions. It restores from the snapshot the copy took."
        ),
        manual=False,
        writes_plex=True,
        trigger="Queued when you press Undo after copying a watch history across.",
    ),
    JobKind(
        kind="row.reconcile",
        label="Remove a row's collections from Plex",
        description=(
            "Takes a row's collections off Plex once they should no longer be there: the row was "
            "deleted or switched off, somebody was dropped from its audience, or it stopped covering a "
            "library it had built in. It only removes collections."
        ),
        manual=False,
        step_only=True,
        trigger=(
            "Queued when you delete a row, switch one off, change how it is built, narrow who gets "
            "it, or drop one of its libraries."
        ),
    ),
    JobKind(
        kind="assistant.run",
        label="Dispatch an approved assistant run",
        description="Starts one approved assistant run. A run with an unknown outcome is not retried.",
        manual=False,
        writes_plex=False,
        trigger="Queued when an assistant run is approved.",
    ),
    JobKind(
        kind="assistant.request_send",
        label="Send approved acquisition requests",
        description=(
            "Sends approved titles to the configured request destination once. "
            "A request with an unknown outcome is never sent again."
        ),
        manual=False,
        writes_plex=False,
        trigger="Queued when an assistant request send is approved.",
    ),
    JobKind(
        kind="assistant.converge",
        label="Apply a change to Plex",
        description=(
            "Applies what a saved change owes Plex, one step at a time. A retry resumes at the first unfinished step."
        ),
        manual=False,
        writes_plex=True,
        trigger="Queued when you save a change that needs work on Plex, or approve one an assistant proposed.",
    ),
    JobKind(
        kind="notify.send",
        label="Send an alert to your webhook",
        description=(
            "Posts one of Shortlist's alerts to the webhook address you saved in Settings. It sends "
            "the events you ticked there and never names anybody."
            "\n\nIt keeps trying for about four and a half hours. If it still cannot get through, it "
            "gives up and the bell shows a failed job."
        ),
        # Not manual: the payload IS the message, so a generic "run it" button would send an empty one.
        manual=False,
        writes_plex=False,  # an HTTP POST to the owner's own webhook; nothing on Plex is touched
        trigger="Queued for each event you ticked in Settings → Notifications, and when you press Send a test.",
        backoff_s=NOTIFY_BACKOFF_S,
    ),
)


BY_KIND: dict[str, JobKind] = {k.kind: k for k in CATALOG}
UNLISTED_JOB = "a background job"


# Kinds the UI may trigger by hand.
KINDS = tuple(k.kind for k in CATALOG if k.manual)


def label_of(kind: str) -> str:
    """What to call this kind in text people read. A kind the catalogue doesn't list is "a background job"."""
    entry = BY_KIND.get(kind)
    return UNLISTED_JOB if entry is None else entry.label


def writes_plex(kind: str) -> bool:
    """Does this kind write to Plex or plex.tv? Unknown kinds are treated as writers — the safe
    default is "take the lock", never "assume it is harmless"."""
    entry = BY_KIND.get(kind)
    return True if entry is None else entry.writes_plex


def routine_kinds() -> tuple[str, ...]:
    """The kinds a successful one of which carries no news — see :attr:`JobKind.routine`.

    Unknown kinds are absent, so anything the catalogue doesn't describe is treated as newsworthy:
    the safe default for a feed whose job is to tell an operator that something happened.
    """
    return tuple(entry.kind for entry in CATALOG if entry.routine)
