"""Response models for the runs router and the effectiveness report derived from them.

These models exist to DESCRIBE the payloads, never to filter them: they give the SPA generated types for
what the routers return. Every model here therefore inherits :class:`PassthroughModel`; read its docstring
before adding one.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from shortlist.server.db.models import RunTrigger
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.rows.empty_rows import EmptyReason

# --- runs -----------------------------------------------------------------------------


class PickOut(PassthroughModel):
    """One delivered recommendation, as the run detail lists it."""

    rank: int
    title: str
    reason: str
    # The Plex ratingKey the poster proxy is keyed on. 0 means the pipeline never matched the title
    # to a library item, or the run predates this field being recorded.
    rating_key: int = 0
    seed_title: str | None  # the watched title that produced it, when the pipeline knows it
    sources: list[str]  # candidate-source ids; [] on picks written before provenance existed
    affinity: float | None  # 0..1, how near the top of the suggesting source's list it sat
    year: int | None = None  # release year (a show's first-air year); null on a cold-start pick
    rating: float | None = None  # TMDB vote_average 0..10 as stored at pick time; 0.0 when unrated
    rating_source: str | None = None  # "tmdb" on runs that record it; null on older runs
    # The score a rating-sorted row was ordered on when the owner chose another service, and its name
    # ("imdb"). 0.0 means that service had no score; null means the row was not sorted on one.
    order_rating: float | None = None
    order_rating_source: str | None = None


class RunUserOut(PassthroughModel):
    """One person's outcome in a run. People who have not finished appear with the same keys and `status:
    "pending"`, so the shape does not change mid-run.
    """

    username: str
    display_name: str  # nickname → Tautulli friendly name → username
    slug: str
    status: str
    error: str | None
    #: `error` with credentials, addresses and the machine id masked, for pasting somewhere public.
    shareable_error: str | None
    reason: str | None  # why a `skipped` result happened — an explanation, not a failure
    duration_ms: int | None  # null while the user is still pending
    llm_tokens: int
    llm_tokens_by_step: dict[str, int]
    exa_searches: int
    #: The engine's own blobs, deliberately left as open maps: their keys belong to the engine, they
    #: have gained fields several times, and legacy runs carry fewer of them.
    diff: dict[str, Any]
    picks: list[PickOut]
    breakdown: list[dict[str, Any]]
    has_trace: bool
    #: What this run decided about each per-person row FOR THIS PERSON:
    #: `{row_slug: "due" | "not_due" | "muted" | "not_in_audience" | "out_of_season" | "sources_unusable"}`.
    #: `reason` explains the person in
    #: one sentence and cannot be attributed to a row, so this is what lets a rows-first view place
    #: somebody under the rows they were skipped for. `{}` on a run recorded before it existed —
    #: which the UI must render as "not recorded", never as "no rows were considered".
    rows_considered: dict[str, str]
    #: What each ROW cost this person: `{"setup_ms", "rows": {slug: {"duration_ms", "blocked_ms"}},
    #: "pools": [...]}`. `null` on a run recorded before this existed — which the UI must render as
    #: "not recorded", never as 0s. `duration_ms` includes `blocked_ms`; work time is the difference.
    #: Tokens are reported per POOL, never per row: pools are shared between rows, so a per-row
    #: token figure would be invented rather than measured.
    cost: dict[str, Any] | None
    #: Slugs of the rows whose don't-repeat and keep-out rules were set aside for this person, because
    #: following them would have left nothing new to pick, or fewer titles than the row's minimum. `[]`
    #: otherwise, and on older runs.
    exclusions_skipped: list[str]
    #: Row slug -> why this run put nothing in it, for a row that was due and got no titles.
    empty_reasons: dict[str, EmptyReason] | None = None


class RunSharedRowOut(PassthroughModel):
    """One shared row's outcome in a run. A shared row is built once for the whole server from pooled history,
    so it belongs to no person and does not appear in `users`.
    """

    collection_slug: str
    row_title: str  # as rendered at run time — a later rename must not rewrite a past run
    status: str
    error: str | None
    shareable_error: str | None  # `error`, masked as `RunUserOut.shareable_error` is
    reason: str | None
    duration_ms: int
    llm_tokens: int
    llm_tokens_by_step: dict[str, int]
    exa_searches: int
    diff: dict[str, Any]
    picks: list[PickOut]
    breakdown: list[dict[str, Any]]
    has_trace: bool


class RunPrivacyOut(PassthroughModel):
    """What this run measured about who can see whose rows. Reporting only."""

    #: Accounts Plex refuses hide rules for that can nonetheless see other people's rows
    #: (`stats.unhideable_rows` keys with a non-empty list).
    can_see_others: list[str]
    #: Accounts whose share filter Plex itself cannot read (`stats.unreadable_filters` keys). None =
    #: not measured (a run recorded before that key existed); [] = measured, none found.
    unreadable_filters: list[str] | None
    #: Accounts whose filter Shortlist wrote and Plex is not applying (`stats.filters_not_enforced`
    #: keys). None = that check did not measure — it has its own flag (`filters_enforcement_measured`),
    #: so a run can measure the rest and not this; [] = measured, none found.
    filters_not_enforced: list[str] | None
    #: The accounts below are ones this run cannot say hide every row, so the page never counts them as
    #: hiding. Each: None = not recorded (a run from before the key existed); [] = recorded, nobody.
    #: Accounts with a Restriction Profile it could not look through (`stats.privacy_unchecked`).
    unchecked: list[str] | None
    #: Accounts whose share-filter write failed (`stats.privacy_write_failed`; the named half of
    #: `promotion_blockers`).
    write_failed: list[str] | None
    #: Accounts the owner chose to leave alone (`users.manage_sharing=0`, `stats.privacy_left_alone`):
    #: they keep none of Shortlist's excludes and see every row, by design. Not a fault.
    left_alone: list[str] | None


class RunSummaryOut(PassthroughModel):
    """One run, as the Runs list shows it."""

    id: int
    #: What started it; `RunTrigger` says which word means what.
    trigger: RunTrigger
    #: Not optional: `runs.started_at` is NOT NULL (migration 0001) and carries an ORM-side `utcnow`
    #: default, so every run row has one. It read `str | None` only because `iso_utc` is typed that
    #: way — the serializer's signature, not this column's.
    started_at: str
    #: When the engine actually began, as opposed to when this row was created. None means the run
    #: never got out of the queue, so it has no duration — it did nothing.
    began_at: str | None
    finished_at: str | None
    status: str
    dry_run: bool
    #: Engine counters (`users_ok`, `titles_added`, …). An open map for the same reason as `diff`.
    stats: dict[str, Any]
    error: str | None  # why the run failed, when the failure belongs to no single person
    promotion_blockers: list[str]  # accounts whose share filter Plex refused
    #: None = this run did not measure privacy: no `stats.unhideable_rows` (an older run, or one that
    #: died before the privacy phase), or a dry run (it records the key but built no rows). The UI must
    #: read that as "not measured", never as "everyone is private". A finding never changes `status` —
    #: every reader that filters on ok/error would drop a run with a new one.
    privacy: RunPrivacyOut | None


class WebShareOut(PassthroughModel):
    """The share of a run's delivered picks that the AI web search found. None means there were no picks."""

    picked: float | None  # the default "Picked for You" row
    all: float | None  # every person's rows


class RunDetailOut(RunSummaryOut):
    """A run plus every person in it, and every shared row it built."""

    users: list[RunUserOut]
    #: Empty on a run recorded before shared rows had a record of their own — the row may well have
    #: built, so the UI says "not recorded for this run" rather than "no shared rows".
    shared_rows: list[RunSharedRowOut]
    #: None when the run did not use the AI web search, so the page shows no line rather than "0%".
    web_share: WebShareOut | None = None


class WarnedRunOut(PassthroughModel):
    """A run that finished ok with a privacy warning."""

    id: int
    privacy: RunPrivacyOut


class UnresolvedRunOut(PassthroughModel):
    """A run with failures that no later run has made good."""

    id: int
    started_at: str
    failed: str  # who and what failed, "2 people failed"; "" when the whole run did
    alert_id: str  # the bell's alert for it, so dismissing either clears both


class RunsSummaryOut(PassthroughModel):
    """Totals for the Runs page header."""

    total: int
    ok: int
    error: int
    last_finished: str | None
    last_status: str | None
    warned: int  # `ok` runs with a privacy warning, over the whole history
    newest_warned: WarnedRunOut | None
    unresolved: UnresolvedRunOut | None


class TraceRequestOut(PassthroughModel):
    """What became of one wanted-but-missing title, keyed `"<tmdb_id>:<media_type>"` on the trace."""

    status: Literal["pending", "sent", "rejected"]
    detail: str
    arr_slug: str | None
    excluded: bool  # on the arr's import-exclusion list — approving is a no-op


class RunUserTraceOut(PassthroughModel):
    """The full pipeline trace for one person in one run.

    It also serves a shared row's trace, which has `history` and no `gathers`, because a shared row is not
    searched for. `username` and `display_name` carry the row's title there.
    """

    username: str
    display_name: str
    status: str
    error: str | None
    reason: str | None
    #: The engine's trace blob and the delivered per-(row, library) ending. Open shapes on purpose —
    #: the trace's stages are the engine's and have changed several times.
    trace: dict[str, Any]
    breakdown: list[dict[str, Any]]
    requests: dict[str, TraceRequestOut]


class RunLogLineOut(PassthroughModel):
    """One line of a run's activity log. Every field except `seq` is optional."""

    # The live in-memory tail returns lines exactly as the progress hook pushed them; only the stored
    # run_log_lines read fills every field. seq is always present because the buffer's sink stamps it.

    seq: int  # monotonic per-run counter; the dedupe key (several lines share a millisecond)
    ts: str | None = None
    run_id: int | None = None
    user: str = ""  # a user slug, or "Shortlist" for the server-wide phases
    stage: str = ""
    #: A tally the UI renders as "113 history · 40 seeds". Values are numbers for every counter and
    #: strings for the label-ish ones (`row`), so it stays an open map.
    counts: dict[str, Any] = Field(default_factory=dict)
    #: Only emitted when there is something to say — null on the lines that have nothing.
    reason: str | None = None
    #: "info" for narration; "warning" / "error" for a line the run's own work logged at that level
    #: (`runs.log.capture_warnings`), whose text is in `reason` and whose `user` is blank. Every line this
    #: server writes carries one; optional so a client may treat a line without it as narration.
    level: str | None = None


class RunCreatedOut(PassthroughModel):
    run_id: int


class RunCancelledOut(PassthroughModel):
    cancelling: bool


class RunsDeletedOut(PassthroughModel):
    deleted: int


# --- effectiveness report -------------------------------------------------------------


class LandingOut(PassthroughModel):
    """The landing rate over a matured cohort: picks old enough to have had their chance to be watched."""

    delivered: int
    watched: int
    #: Same cohort, stricter numerator — the picks they saw out rather than sampled.
    finished: int
    finished_rate: float | None
    rate: float | None
    cohort_from: str | None
    cohort_to: str | None
    matured_days: int


class ViewingShareOut(PassthroughModel):
    """Of the titles people watched in the window, how many their Shortlist row had shown them."""

    #: Distinct (person, title) pairs watched in the window, by people Shortlist builds rows for.
    watched: int
    #: Of those, the ones a row of theirs was showing when they watched it. Always <= `watched`.
    from_rows: int
    rate: float | None


class OverallOut(PassthroughModel):
    """Headline counts for the window, with the change vs the previous equal period."""

    delivered: int
    watched: int
    watched_prev: int | None  # null on the `all` window, which has no previous period
    watched_delta: int | float | None
    #: Of the picks credited in this window, the ones they finished — always <= `watched`, because
    #: both are windowed on when the pick was credited. `watched - finished` is the middle state: a
    #: series they are into but have not seen out. A difference, not a third independent count.
    #:
    #: Carries NO `_prev`/`_delta` pair, unlike its neighbours: this window's finishes are counted as
    #: of now while the previous window's had an extra period to complete, so a steady server reports
    #: a permanent decline. See `report_service.effectiveness`.
    finished: int
    #: The engagement split, from live playback rather than Plex's flag. `bounced` got under 5% in —
    #: opened and closed, which reads as "wrong pick entirely"; `dropped` got further and still never
    #: finished. Both count only picks a live session actually observed, so a title we never watched
    #: anyone play is in neither: unknown is not the same as zero.
    bounced: int
    dropped: int
    #: From the title joining their row to their first watch of it. Personal rows only.
    median_days_to_watch: float | None
    landing: LandingOut
    viewing_share: ViewingShareOut


class WatchSyncOut(PassthroughModel):
    last: str | None
    next: str | None
    #: When the live playback listener last connected. It is a separate mechanism from the scheduled
    #: sync above and fails independently — and it is the ONLY source of a partial watch, so a dead
    #: socket costs the one signal Plex's watched flag cannot give.
    live_since: str | None
    #: Set while the listener is down, cleared when it reconnects. Null is the healthy case.
    live_down_since: str | None


class CoverageOut(PassthroughModel):
    """Who is covered. `users_enabled` and `rows_enabled` describe the server now and are not limited to the
    report window.
    """

    users_enabled: int
    users_total: int
    users_with_picks: int
    #: Got a pick in this window and watched none of it. Emitted rather than derived: the UI cannot
    #: compute it from the other two, which count differently-scoped populations.
    users_idle: int
    users_watched: int
    users_watched_delta: int | float | None
    rows_enabled: int


class ReportRunsOut(PassthroughModel):
    total: int  # all-time: it is the odometer
    in_window: int
    in_window_delta: int | float | None
    last_finished: str | None
    last_status: str | None
    errors_last: int


class ReportRequestsOut(PassthroughModel):
    sent: int
    pending: int
    watched_after_sent: int  # requests that paid off: asked for, then watched
    #: Titles sent long enough ago to judge that nobody has watched since.
    old_unwatched: int


class TrendPointOut(PassthroughModel):
    #: First day of the day, week (Monday) or month the bar covers, "YYYY-MM-DD" in the server's time zone;
    #: `trend_unit` says which.
    start: str
    watched: int
    #: Of the picks credited in THIS bar, how many have since been finished — bucketed by
    #: `watched_at`, the same key as `watched`, so it is always a subset and the chart can stack the
    #: two. A past bar's figure grows when someone finally finishes an old series.
    finished: int


class PerUserOut(PassthroughModel):
    #: Their user id, so the dashboard can link the name to their page.
    id: int
    username: str
    display_name: str
    slug: str
    #: False for someone the owner has since disabled; their window history is still listed.
    enabled: bool
    delivered: int
    watched: int
    finished: int


class PerRowOut(PassthroughModel):
    """One (row, library) line. A row targeting >1 library is one Plex collection per library."""

    slug: str
    section_key: str
    library: str
    name: str
    deleted: bool  # history from a row that no longer exists
    delivered: int
    watched: int
    finished: int


class WatcherOut(PassthroughModel):
    id: int
    name: str


class TopTitleOut(PassthroughModel):
    tmdb_id: int
    media_type: str
    title: str
    watchers: int
    #: Plex's key for the poster; 0 when no delivery or watch history ever matched it to the library.
    rating_key: int
    year: int | None
    #: The newest three people who watched it in the window, for faces beside `watchers`.
    watcher_sample: list[WatcherOut]
    #: The names of the rows it was watched from, as the recent feed names them.
    rows: list[str]


class RecentWatchOut(PassthroughModel):
    #: Null once the person has left the server — the watch stays on record with nowhere to link to.
    user_id: int | None
    username: str
    display_name: str
    title: str
    media_type: str
    #: For the look-up links (TMDB, IMDb, Trakt).
    tmdb_id: int
    #: Plex's key for the poster; 0 when nothing on record matched it to the library.
    rating_key: int
    year: int | None
    row: str
    library: str
    seed_title: str
    #: Their latest play of the title, which can be long after the row was credited with it.
    watched_at: str | None
    #: Whether they saw it OUT, as opposed to Plex's binary watched flag — which for a series trips
    #: on its first finished episode. Measured on a real server: 21 of 158 credited show picks had
    #: actually been finished, so a feed that says "watched" for all of them overstates the answer
    #: on the very page that exists to report it. Null means credited but not finished.
    finished_at: str | None


class EffectivenessReportOut(PassthroughModel):
    """The dashboard tracking report for one window."""

    #: Echoed back NORMALISED: `report_service.effectiveness` falls back to the default for anything
    #: outside this set, so an unknown `?window=` never reaches the payload.
    window: Literal["7", "30", "90", "all"]
    window_days: int | None  # null on the `all` window
    since: str | None
    first_pick: str | None  # the oldest pick on record — lets the UI explain a flat window selector
    overall: OverallOut
    watch_sync: WatchSyncOut
    coverage: CoverageOut
    runs: ReportRunsOut
    requests: ReportRequestsOut
    #: Whether anything has ever been watched, whatever the window.
    ever_watched: bool
    trend_unit: Literal["day", "week", "month"]
    trend: list[TrendPointOut]
    per_user: list[PerUserOut]
    per_row: list[PerRowOut]
    top_titles: list[TopTitleOut]
    recent: list[RecentWatchOut]


class DeletedRowOut(PassthroughModel):
    """History belonging to a row that no longer exists."""

    slug: str
    #: Pick rows PLUS shared-row watch credits. A shared row writes no picks at all, so for one of
    #: those this number is entirely watch credits — the name is kept for wire compatibility, and it
    #: always equals what the DELETE will remove.
    picks: int
    first_seen: str | None
    last_seen: str | None


class ClearedDeletedRowsOut(PassthroughModel):
    cleared: int
    #: Pick rows PLUS shared-row watch credits removed — see `DeletedRowOut.picks`.
    picks: int
    slugs: list[str]


class SyncStartedOut(PassthroughModel):
    started: bool
    #: The queued `sync.history` job, so the caller can follow it like any other job.
    job_id: int
