"""The effectiveness report's computation: is Shortlist actually getting watched?

All of it is synchronous SQLAlchemy over the whole picks table, so callers run it in a worker thread: on the
event loop one dashboard load stalls SSE, ``/api/system/health`` and every other request.

Everything is windowed (7/30/90/all): a lifetime ratio measures how long Shortlist has been installed rather
than how good the picks are.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from statistics import median

from sqlalchemy import String, and_, case, cast, exists, func, literal, or_, select, tuple_, union_all
from sqlalchemy.orm import Session, aliased

from shortlist.engine.models import DEFAULT_ROW_TEMPLATE, TRAILER_SOURCE
from shortlist.engine.rows import placeholders
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    PickRow,
    RequestCandidate,
    RowDeliverySnapshot,
    Run,
    RunSharedRow,
    RunUser,
    SharedRowWatch,
    User,
    WatchedTitle,
    WatchEvent,
    WatchSession,
    iso_utc,
)
from shortlist.server.db.scopes import BUILT_FOR, FULL_RUN
from shortlist.server.services.report_cache import current_generation, get_cached_report, store_report
from shortlist.server.services.runs.pick_outcomes import HIT_WINDOW_DAYS
from shortlist.server.services.watching.stream import STREAM_CONNECTED_KEY, STREAM_DOWN_SINCE_KEY
from shortlist.server.settings_store import SettingsStore

_PLACEHOLDER = re.compile(r"\{[^}]+\}")

#: Selectable report windows, in days. ``None`` = all time.
WINDOWS: dict[str, int | None] = {"7": 7, "30": 30, "90": 90, "all": None}
DEFAULT_WINDOW = "30"

#: Above this many weekly bars, the all-time trend is drawn by month.
MAX_TREND_WEEKS = 52
#: Lines in the recent-watches feed.
RECENT_LIMIT = 20

# A title within one person's set: (tmdb_id, media_type). `.concat()` (SQL `||`), never func.concat —
# the latter needs SQLite >= 3.44 and the runtime image ships 3.40.
_TITLE = cast(PickRow.tmdb_id, String).concat("-").concat(PickRow.media_type)
# A title across everyone: prefix the person, so one film recommended to two people counts twice.
_PERSON_TITLE = cast(PickRow.user_id, String).concat("-").concat(_TITLE)
#: A trailer row's picks are titles the server lacks: nobody could have watched one, so none counts as shown.
_PLAYABLE = PickRow.sources != TRAILER_SOURCE

# The same identity for a SHARED-row watch. Shared rows write no `picks`, so their credits live in
# `shared_row_watches` — and the headline counts must include them, because `overall.bounced` and
# `overall.dropped` already do (they come off `resolve_outcomes`). Leaving them out of `watched` let
# the Dropped tile exceed the Watched tile beside it: an abandonment with no start.
_SHARED_TITLE = cast(SharedRowWatch.tmdb_id, String).concat("-").concat(SharedRowWatch.media_type)
_SHARED_PERSON_TITLE = cast(SharedRowWatch.user_id, String).concat("-").concat(_SHARED_TITLE)


def _monday_of(column):
    """SQL: the Monday, as "YYYY-MM-DD", of the week ``column`` falls in, in the server's time zone."""
    return func.date(column, "localtime", "weekday 0", "-6 days")


def _bucket_of(column, unit: str):
    """SQL: the first day, as "YYYY-MM-DD", of the day, week or month ``column`` falls in.

    In the server's time zone (the container's TZ), not the UTC the column is stored in: an evening watch
    belongs to that evening. The dates :func:`_trend_buckets` is given must be local too.
    """
    if unit == "day":
        return func.date(column, "localtime")
    if unit == "month":
        return func.date(column, "localtime", "start of month")
    return _monday_of(column)


def _trend_buckets(
    today: date, days: int | None, first: date | None, opens: date | None = None
) -> tuple[str, list[date]]:
    """The trend chart's unit and the first day of each bar, oldest first, quiet ones included.

    Args:
        today: Today, in the server's time zone, as are the other dates.
        days: The report window's length; None for all time.
        first: The oldest pick or watch on record. A new install is not shown blanks before it.
        opens: The day the report window opens; None for all time. It opens partway through that day, whose
            bar is drawn too, so the bars add up to the watches counted beside the chart.

    Returns:
        ``("day" | "week" | "month", starts)``. Up to 30 days is drawn by day; longer windows by week, and
        all time by month once it would be more than :data:`MAX_TREND_WEEKS` weeks.
    """
    unit = "day" if days is not None and days <= 30 else "week"
    if first is None:
        return unit, []
    if opens is not None:
        first = max(first, opens)
    if unit == "day":
        return unit, [first + timedelta(days=n) for n in range((today - first).days + 1)]
    start = first - timedelta(days=first.weekday())
    weeks = (today - start).days // 7 + 1
    if days is not None or weeks <= MAX_TREND_WEEKS:
        return unit, [start + timedelta(weeks=n) for n in range(weeks)]
    months = (today.year - first.year) * 12 + today.month - first.month + 1
    return "month", [
        date(first.year + (first.month - 1 + n) // 12, (first.month - 1 + n) % 12 + 1, 1) for n in range(months)
    ]


def _rate(watched: int, delivered: int) -> float | None:
    return round(watched / delivered, 3) if delivered else None


def _delta(current: int | float | None, previous: int | float | None) -> float | None:
    """Change vs the previous equal-length period, or None when there is nothing to compare against
    (the ``all`` window, or a stat that was null in either period)."""
    if current is None or previous is None:
        return None
    return round(current - previous, 1)


def _earliest(*values: datetime | None) -> datetime | None:
    """The earliest of the given moments, ignoring the missing ones; None when all are missing."""
    known = [v for v in values if v is not None]
    return min(known) if known else None


def _period_is_comparable(started_running: datetime | None, prev_since: datetime | None) -> bool:
    """Is the previous period one Shortlist was installed for its WHOLE length?

    A pure function so the boundary can actually be tested. `effectiveness` reads its own clock, so
    from outside there is no way to land a timestamp exactly on `prev_since` — the `<=` here was
    therefore untestable through the API and a mutation to `<` survived a full audit.

    `<=`, not `<`: an app whose first evidence lands exactly at the previous window's start covered
    that window completely. Refusing it throws away a fair comparison on the one day it first
    becomes available.

    Args:
        started_running: Earliest evidence Shortlist was running — first pick or first run.
        prev_since: Start of the previous period, or None for the `all` window.

    Returns:
        True when a previous-period figure is worth computing at all.
    """
    if prev_since is None or started_running is None:
        return False
    return started_running <= prev_since


def _in_period(column, start, end=None) -> list:
    """Filters restricting `column` to [start, end). Empty when start is None (all time)."""
    clauses = []
    if start is not None:
        clauses.append(column >= start)
    if end is not None:
        clauses.append(column < end)
    return clauses


def _watched_in(start, end=None) -> list:
    """Filters for picks WATCHED in [start, end) — the numerator side of every count here.

    Always a range, which leaves out the unwatched too: SQLite reads all of `picks` for a lone IS NOT NULL.
    """
    return _in_period(PickRow.watched_at, start or datetime.min, end)


def _finished_in(start, end=None) -> list:
    """Filters for picks credited in [start, end) that have since been FINISHED.

    The window is asked of ``watched_at``, NOT ``finished_at``, and that is the whole point: the UI
    prints the pair as "N watched · M finished" and draws M inside the bar of N, which is only ever
    true if M is a genuine subset of N for the same window.

    Windowing on ``finished_at`` breaks that. A series credited in June and finished in August gives
    `0 watched · 1 finished` in an August window — nonsense text, and a segment wider than the bar
    containing it. Pinned by `test_report_finished_window.py`.

    So the question is "of the picks credited in this window, how many are finished", and the cost is
    accepted deliberately: a series finished this week but credited months ago lands in the window it
    was credited in, not this one. That is the reading the whole dashboard already uses — `watched`
    itself is bucketed by when the pick was credited, not by anything else.
    """
    return [PickRow.finished_at.isnot(None), *_watched_in(start, end)]


def _rank_titles(counts: dict[tuple[int, str], int], limit: int) -> list[tuple[tuple[int, str], int]]:
    """Most watchers first, ties broken by tmdb id then media type — a TOTAL order.

    Its own function so the ordering can be tested directly. Driven from the database it cannot be:
    SQLite emits `GROUP BY` output in ascending key order and Python's sort is stable, so a
    DB-populated test is already in tie-break order before the tie-break runs, and passes with it
    deleted. The only test with teeth hands this a dict whose insertion order is wrong.

    Without the tie-break, equal-scoring titles reshuffle between two renders of identical data —
    the list visibly jumping around on refresh.
    """
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:limit]


def _grouped_union(session: Session, cols, key_expr, filters, s_cols, s_key, s_filters) -> dict:
    """{group key -> count of DISTINCT identities} across `picks` and `shared_row_watches` together.

    The grouped twin of :func:`_distinct_across_both`. The union is over `(group, identity)` PAIRS, so
    an identity appearing on both sides under the same group is counted ONCE — which is what makes it
    safe for `per_user`, where one person can watch a title carried by a personal row and a shared one
    at the same time. Summing two grouped counts reports that person as having watched two titles.
    """
    both = (
        session.query(*cols, key_expr.label("k"))
        .filter(*filters)
        .union(session.query(*s_cols, s_key.label("k")).filter(*s_filters))
        .subquery()
    )
    group = [both.c[name] for name in list(both.c.keys())[:-1]]
    rows = session.query(*group, func.count()).group_by(*group).all()
    return {(r[:-1] if len(group) > 1 else r[0]): r[-1] for r in rows}


def _trend_counts(session: Session, start: datetime | None, unit: str) -> dict[str, tuple[int, int]]:
    """{first day of a bar -> (watched, finished)} for one period, each person's title counted once.

    A title recommended again and watched again is credited on two dates. It counts in the bar of the first one,
    so the bars add up to `_watched_count` and `_finished_count`. A past bar's finished part grows when someone
    finishes a series they started then.
    """
    credits = union_all(
        select(_PERSON_TITLE.label("who"), PickRow.watched_at.label("at"), PickRow.finished_at.label("done")).where(
            *_watched_in(start)
        ),
        select(_SHARED_PERSON_TITLE, SharedRowWatch.watched_at, SharedRowWatch.finished_at).where(
            *_shared_watched_in(start)
        ),
    ).subquery()
    titles = (
        select(func.min(credits.c.at).label("at"), func.max(credits.c.done).label("done"))
        .group_by(credits.c.who)
        .subquery()
    )
    bucket = _bucket_of(titles.c.at, unit)
    rows = session.execute(select(bucket, func.count(), func.count(titles.c.done)).group_by(bucket))
    return {day: (watched, finished) for day, watched, finished in rows}


def _count_titles(session: Session, *filters, by: tuple = ()) -> dict:
    """{group -> how many titles people were given}, each person's title counted once.

    The rows are made distinct first and then counted. ``count(distinct a || b || c)`` gives the same answer about
    three times slower, because it builds and compares a string for every pick on record.
    """
    titles = (
        session.query(*by, PickRow.user_id, PickRow.tmdb_id, PickRow.media_type).filter(*filters).distinct().subquery()
    )
    group = [titles.c[column.key] for column in by]
    rows = session.query(*group, func.count()).select_from(titles).group_by(*group).all()
    return {(r[:-1] if len(group) > 1 else r[0]): r[-1] for r in rows}


def _count_all_titles(session: Session, *filters) -> int:
    """How many titles people were given, each person's title counted once."""
    titles = session.query(PickRow.user_id, PickRow.tmdb_id, PickRow.media_type).filter(*filters).distinct()
    return session.query(func.count()).select_from(titles.subquery()).scalar() or 0


def _counts(session: Session, group_cols, key_expr, start, shared_cols=None, shared_key=None) -> dict:
    """{group key -> (delivered, watched, finished)} distinct-title counts for one period.

    `delivered` counts picks CREATED in the period; `watched` counts picks WATCHED in it —
    deliberately not the same set. A pick delivered last month and watched this week is a watch this
    week, and pinning it to its delivery period would hide it entirely. These are counts, never a
    ratio, so the mismatch is honest rather than misleading.

    Picks are always counted once per person and title. `key_expr` and `shared_key` name that identity only where
    shared-row credits are folded in, so they must be as fine as person and title within a group.

    `finished` is a subset of `watched`: the picks they saw out rather than sampled. The gap between
    the two is the whole point of the split — a TV row scores a `watched` on a single episode, so
    ranking rows on that number alone flatters television for a structural reason.

    `shared_cols`/`shared_key` fold SHARED-row credits into `watched`/`finished` — needed because the
    headline tiles count them, and a "People watching: 4" above a By-person section where every bar
    reads 0 is the two being read as one population when they are not.

    Deliberately NOT into `delivered`: a shared row is one collection for the whole server, so there
    is no per-person delivery to count, and inventing one would be a number with no referent. The UI
    renders `delivered` only when it is above zero and never as a fraction of `watched` (two counts
    over different sets, by design), so a shared-only line reads "1 watched" with no delivery clause —
    which is the truth.
    """
    cols = list(group_cols) if isinstance(group_cols, (list, tuple)) else [group_cols]
    s_cols = (
        (list(shared_cols) if isinstance(shared_cols, (list, tuple)) else [shared_cols])
        if shared_cols is not None
        else None
    )

    delivered = _count_titles(session, _PLAYABLE, *_in_period(PickRow.created_at, start), by=tuple(cols))
    if s_cols is None:
        watched = _count_titles(session, *_watched_in(start), by=tuple(cols))
        finished = _count_titles(session, *_finished_in(start), by=tuple(cols))
    else:
        # A UNION per group, never a sum. Summing double-counts `per_user`: one person who watched a
        # title carried by BOTH a personal and a shared row is one title watched, and each scan
        # returns it. Pinned by `test_shared_row_watches.py::TestTheBreakdownsAgreeWithTheTiles`,
        # which caught exactly that when this was a sum.
        watched = _grouped_union(
            session, cols, key_expr, _watched_in(start), s_cols, shared_key, _shared_watched_in(start)
        )
        finished = _grouped_union(
            session, cols, key_expr, _finished_in(start), s_cols, shared_key, _shared_finished_in(start)
        )
    return {
        k: (delivered.get(k, 0), watched.get(k, 0), finished.get(k, 0))
        for k in set(delivered) | set(watched) | set(finished)
    }


def _shared_watched_in(start, end=None) -> list:
    """`_watched_in` for a shared-row credit — same column meaning, same window."""
    return [SharedRowWatch.watched_at.isnot(None), *_in_period(SharedRowWatch.watched_at, start, end)]


def _shared_finished_in(start, end=None) -> list:
    """Windowed on `watched_at`, exactly like `_finished_in` and for the same reason: finished must
    be a genuine subset of watched for the same window, or the UI draws a segment wider than its bar."""
    return [SharedRowWatch.finished_at.isnot(None), *_shared_watched_in(start, end)]


def _distinct_across_both(session: Session, picks_expr, picks_filters, shared_expr, shared_filters) -> int:
    """Count distinct values of one identity across `picks` and `shared_row_watches` together.

    A UNION, not a sum: someone who watched a title that was on BOTH a personal and a shared row is
    one person-title, and adding two counts would report them twice. SQL `UNION` dedupes, which is the
    same "one outcome per person-title" rule `resolve_outcomes` applies on the other side.
    """
    combined = (
        session.query(picks_expr.label("k"))
        .filter(*picks_filters)
        .union(session.query(shared_expr.label("k")).filter(*shared_filters))
    ).subquery()
    return session.query(func.count()).select_from(combined).scalar() or 0


def _watched_count(session: Session, start, end=None) -> int:
    return _distinct_across_both(
        session, _PERSON_TITLE, _watched_in(start, end), _SHARED_PERSON_TITLE, _shared_watched_in(start, end)
    )


def _finished_count(session: Session, start, end=None) -> int:
    return _distinct_across_both(
        session, _PERSON_TITLE, _finished_in(start, end), _SHARED_PERSON_TITLE, _shared_finished_in(start, end)
    )


def _watchers_count(session: Session, start, end=None, *, enabled_only: bool = False) -> int:
    """People who watched in the period.

    `enabled_only` restricts it to people enabled NOW. The dashboard prints the figure as "N of
    `users_enabled`", and `users_enabled` is current: counting someone the owner has since disabled
    could put N above that denominator, or out of step with the list beside it.
    """
    picks_filters = _watched_in(start, end)
    shared_filters = _shared_watched_in(start, end)
    if enabled_only:
        enabled = session.query(User.id).filter(*BUILT_FOR)
        picks_filters = [*picks_filters, PickRow.user_id.in_(enabled)]
        shared_filters = [*shared_filters, SharedRowWatch.user_id.in_(enabled)]
    return _distinct_across_both(session, PickRow.user_id, picks_filters, SharedRowWatch.user_id, shared_filters)


def _joined_row_at(deliveries: dict[str, datetime], row_deliveries: set[str]) -> datetime:
    """When a title's latest unbroken stay in a row began.

    Args:
        deliveries: The row's deliveries that held the title, up to the watch: {minute -> exact moment}.
        row_deliveries: The minute of every delivery of that row since the title's first one.

    Returns:
        The oldest delivery reached going back from the title's newest one without meeting a delivery that
        lacked it. Counted in deliveries, not days, so a weekly row and a nightly one follow one rule.
    """
    newest = max(deliveries)
    joined = deliveries[newest]
    for minute in sorted((m for m in row_deliveries if m < newest), reverse=True):
        if minute not in deliveries:
            break
        joined = deliveries[minute]
    return joined


def _in_the_library_shown_last(rows: dict[tuple, dict[str, datetime]]) -> dict[tuple, dict[str, datetime]]:
    """One library for each row: the one whose delivery held the title nearest the watch.

    Crediting stamps a title in every library its row ever delivered it to. One that dropped it long ago, or was
    renamed or taken off the row since, is not where it was watched from.

    Args:
        rows: {(user id, row slug, library) -> {minute -> exact moment}} for one person's title.
    """
    last: dict[str, tuple] = {}
    for row, kept in rows.items():
        slug = row[1]
        if slug not in last or max(kept) > max(rows[last[slug]]):
            last[slug] = row
    return {row: rows[row] for row in last.values()}


def _median_days_to_watch(session: Session, start: datetime | None) -> float | None:
    """The middle value of the days from a title joining someone's row to their first watch of it.

    Over titles first watched since ``start`` (None = all time). A title that left the row and came back
    counts from when it came back, not from the first time it was ever recommended. A median, because the few
    titles that sit in a row for months would otherwise set the figure for everyone.

    SHARED rows are deliberately EXCLUDED, unlike every other figure that counts a watch, and for the
    same reason `landing` excludes them: this measures an interval whose start is a per-person
    delivery, and a shared row has none. Its only delivery time is `RunSharedRow.delivered_at` — one
    moment for the whole server, re-stamped nightly — so "when was this title first put in front of
    THIS person" would have to be recovered by scanning each run's picks JSON backwards. That is a
    fragile answer to a question the row cannot really be asked, and inventing one would put a number
    with no referent into a figure that reads as fact.
    """
    # One delivery's picks can be saved milliseconds apart, so a delivery is told by its minute. Not by
    # `run_id`: clearing the run history empties that. Cut from the stored text ("2026-08-22 12:00:00.000000"),
    # because this reads most of the table and `strftime` takes twice as long.
    minute = func.substr(PickRow.created_at, 1, len("2026-08-22 12:00"))

    # {person's title -> {first watch}} and, for the rows credited with it, the deliveries that held it. Crediting
    # stamps every delivery up to the watch (`pick_outcomes._apply_outcomes`), so the credited picks are all of them.
    first_watch: dict[tuple, datetime] = {}
    held: dict[tuple, dict[tuple, dict[str, datetime]]] = {}
    for user_id, slug, library, tmdb_id, media_type, at, created, watched in session.query(
        PickRow.user_id,
        PickRow.collection_slug,
        PickRow.library,
        PickRow.tmdb_id,
        PickRow.media_type,
        minute,
        PickRow.created_at,
        PickRow.watched_at,
    ).filter(_PLAYABLE, PickRow.watched_at.isnot(None)):
        title = (user_id, tmdb_id, media_type)
        if title not in first_watch or watched < first_watch[title]:
            first_watch[title] = watched
            held[title] = {}
        if watched == first_watch[title]:
            held[title].setdefault((user_id, slug, library), {})[at] = created
    held = {
        title: _in_the_library_shown_last(rows)
        for title, rows in held.items()
        if start is None or first_watch[title] >= start
    }
    if not held:
        return None

    row_deliveries: dict[tuple, set[str]] = defaultdict(set)
    for user_id, slug, library, at in (
        session.query(PickRow.user_id, PickRow.collection_slug, PickRow.library, minute)
        .filter(
            PickRow.collection_slug.in_({slug for rows in held.values() for _user, slug, _library in rows}),
            PickRow.created_at >= min(at for rows in held.values() for kept in rows.values() for at in kept.values()),
        )
        .distinct()
    ):
        row_deliveries[(user_id, slug, library)].add(at)

    days = [
        # In two rows at once: from whichever showed it to them first.
        (first_watch[title] - min(_joined_row_at(kept, row_deliveries[row]) for row, kept in rows.items()))
        / timedelta(days=1)
        for title, rows in held.items()
    ]
    # Two places, not one: the dashboard rounds to whole days, and 2.47 rounded twice reads as 3.
    return round(median(days), 2)


def _viewing_share(session: Session, since: datetime | None) -> dict:
    """Of the titles people watched in the window, how many their Shortlist row had shown them.

    The dashboard's rate. The landing rate it replaced there divides by every title ever SHOWN, and a
    20-to-30 title row is mostly titles nobody will watch, so it sat under 1% whether Shortlist was
    working or not (71 of 10,898 on a real server). What a recommendation competes for is what people
    actually watch, so that is the denominator here.

    Each person counts from their OWN first pick, never from before it: viewing from before a row existed
    for them is not something a row could have shown. A server-wide start got this wrong twice: a 90-day window reached
    back before the install (1,412 titles watched against 804 for all time on a real server), and a
    person enabled last week had their whole window counted. Dry runs write no picks, so time in safe
    mode never counts. Only people Shortlist builds rows for (enabled) count, on both sides.

    People with no picks are left out entirely, even if a shared row reaches them. Their shared-row
    credits still count for everyone who IS counted, but a credit must never decide who is: starting
    someone at their first shared-row watch selects people by outcome, and turned a real 1 of 51 into
    100%. Also kept rather than modelled: viewing in a library none of their rows target still counts
    (a Movies-only row competes with their TV too) — an understatement.

    Cost: the per-person first pick is a GROUP BY over `picks`. `ix_picks_user_created` (user_id, created_at) is
    the index that serves it (measured: first pick per user 211ms -> 18ms on 160k rows).

    A watch is dated by `source_viewed_at` when it has one. A history transfer scrobbles every title
    "now" and keeps the true date there, and 2,000 titles watched today would bury the real ones. A
    transferred title watched again takes Plex's newer date at the next sync (`watching.cache._upsert`).

    `from_rows` is taken INSIDE `watched`: a pick the live listener credited before the nightly sync has
    recorded the watch would otherwise count as more than all of it. It reads as "a title their row gave
    them", not as proof the row caused this particular watch.

    The credit is NOT windowed, only the watch is. A title counts on both sides when it was watched in
    the window, and `watched` dates it by its LATEST view, which moves with every new episode, while the
    credit is stamped once, on the first watch. Windowing the credit too dropped a series someone started
    from their row before the window, and is still watching, out of "from rows" on the short windows only.
    """
    enabled = [uid for (uid,) in session.query(User.id).filter(*BUILT_FOR)]
    first = {
        uid: at
        for uid, at in session.query(PickRow.user_id, func.min(PickRow.created_at))
        .filter(PickRow.user_id.in_(enabled))
        .group_by(PickRow.user_id)
    }
    if not first:
        return {"watched": 0, "from_rows": 0, "rate": None}
    start_for = {uid: at if since is None else max(since, at) for uid, at in first.items()}
    earliest = min(start_for.values())

    when = func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at)
    watched: set[tuple] = set()
    for uid, tmdb_id, title, year, media, viewed, episodes in session.query(
        WatchedTitle.user_id,
        WatchedTitle.tmdb_id,
        WatchedTitle.title,
        WatchedTitle.year,
        WatchedTitle.media_type,
        when,
        WatchedTitle.viewed_leaf_count,
    ).filter(WatchedTitle.user_id.in_(list(start_for)), when >= earliest):
        if viewed < start_for[uid]:
            continue
        if media == "show" and episodes == 0:
            # Played earlier, episodes since deleted (#173): Plex keeps the show's old date, and an
            # Agregarr trailer play leaves the same state. Not a watch the row could have earned.
            continue
        # A title Plex never matched to TMDB is still a title they watched; it just cannot be a pick. Keyed
        # on its name, not its ratingKey, which is only unique within one library — the same film in
        # "Movies" and "4K Movies" is one title.
        watched.add((uid, media, tmdb_id) if tmdb_id is not None else (uid, media, "title", title.lower(), year))
    credited = {
        (uid, media, tmdb_id)
        for uid, media, tmdb_id in session.query(PickRow.user_id, PickRow.media_type, PickRow.tmdb_id).filter(
            PickRow.user_id.in_(list(start_for)), PickRow.watched_at.isnot(None)
        )
    } | {
        (uid, media, tmdb_id)
        for uid, media, tmdb_id in session.query(
            SharedRowWatch.user_id, SharedRowWatch.media_type, SharedRowWatch.tmdb_id
        ).filter(SharedRowWatch.user_id.in_(list(start_for)), SharedRowWatch.watched_at.isnot(None))
    }
    from_rows = len(watched & credited)
    return {"watched": len(watched), "from_rows": from_rows, "rate": _rate(from_rows, len(watched))}


def _landing(session: Session, now: datetime, days: int | None) -> dict:
    """The landing rate, over a MATURED cohort.

    The equally-long window ending ``HIT_WINDOW_DAYS`` ago — i.e. the most recent stretch of picks
    that have all had their chance. A pick's chance actually ends when its row drops it, which is
    usually sooner; this stays the conservative outer bound, and a younger pick is excluded because
    including it would recreate the very bug this rewrite exists to fix, inside a smaller box. Note
    this is a SHIFTED window, not an intersection with the selected one: for `window=30` the cohort
    is [now-60d, now-30d). The UI prints `cohort_from`/`cohort_to` so the dates are never left to be
    inferred.
    """
    matured_until = now - timedelta(days=HIT_WINDOW_DAYS)
    matured_since = matured_until - timedelta(days=days) if days is not None else None
    cohort = [_PLAYABLE, *_in_period(PickRow.created_at, matured_since, matured_until)]
    delivered = _count_all_titles(session, *cohort)
    watched = _count_all_titles(session, *_watched_in(None), *cohort)
    # `watched_at IS NOT NULL` alongside it, for the reason `_finished_in` exists: the UI draws
    # finished INSIDE watched, so the subset is enforced where it is counted rather than assumed
    # from the writer. Nothing clears `watched_at` today; this is what keeps that from mattering.
    finished = _count_all_titles(session, *_finished_in(None), *cohort)
    return {
        "delivered": delivered,
        "watched": watched,
        # Same matured cohort, stricter numerator. Both rates are over the same picks, so they are
        # directly comparable with each other.
        "finished": finished,
        "finished_rate": _rate(finished, delivered),
        "rate": _rate(watched, delivered),
        "cohort_from": iso_utc(matured_since) if matured_since else None,
        "cohort_to": iso_utc(matured_until),
        "matured_days": HIT_WINDOW_DAYS,
    }


class RowNamer:
    """Renders a row slug + library into the name the dashboard shows for that line.

    Picks outlive the row that made them (deleting a row keeps its watch history), and a slug with no
    Collection behind it must NOT borrow the default row's template — every deleted row would then
    render "✨ Movies Picked for You" and the breakdown would show the default row two, three, five
    times over with different numbers. Those are labelled by slug instead, and flagged ``deleted``.
    """

    def __init__(self, session: Session, default_template: str) -> None:
        self._default = default_template
        # The row's own template, the default row falling back to the global one (the per-user
        # override tier of engine `resolve_row_template` is dropped for this aggregate label, and a
        # custom row uses its stored name). Rendered per library below.
        # The default row's template is the GLOBAL one, full stop — never its own column. The engine
        # forces that column empty when it builds specs, so reading it
        # here made reports the one surface that could disagree with what Plex actually got: a
        # database carrying a stale value (written before the API guarded it) shows the old name for
        # ever, while delivery uses the global. Ignoring it makes this match delivery on both old and
        # new databases, so no migration is needed to clean the column up.
        rows = session.query(Collection).all()
        self._templates = {
            c.slug: (default_template if c.slug == DEFAULT_SLUG else (c.name_template or c.name)) for c in rows
        }
        self._names = {c.slug: c.name for c in rows}

    def template(self, slug: str) -> str | None:
        """This row's name template, or None once the row itself is gone."""
        if slug in self._templates:
            return self._templates[slug]
        # The default row's title is a global setting, so it still has a name once the row is deleted.
        return self._default if slug == DEFAULT_SLUG else None

    def label(self, slug: str, library: str) -> str:
        """The row's display name for THIS library: `{library_name}` becomes the library ("Movies"),
        and any other placeholder (e.g. `{top_seed}`, which is per-person) becomes an ellipsis. A
        deleted row has no template left, so its slug is the only identity it still has.

        The ellipsis matters. Dropping the placeholder outright rendered `🎯 Because you watched
        {top_seed}` as "🎯 Because you watched" — a sentence that stops mid-clause and reads as a
        truncation bug rather than as a name. It is genuinely per-person and there is no single value
        to print at this level, so the omission is shown rather than hidden.
        """
        template = self.template(slug)
        if template is None:
            return slug
        # A seasonal row's name follows the calendar and a report spans it, so it reads as what it is.
        template = template.replace(placeholders.SEASON_EMOJI, "").replace(placeholders.SEASON, "Seasonal")
        name = _PLACEHOLDER.sub(lambda m: library if m.group(0) == placeholders.LIBRARY_NAME else "\u2026", template)
        # Drop the space the placeholder left behind, so it reads "watched…" not "watched …", but not one after a colon.
        name = re.sub(r"(?<!:) \u2026", "\u2026", " ".join(name.split()))
        if any(char.isalnum() for char in name):
            return name
        # A template that is nothing but a placeholder ("{top_seed}" alone) would render as a bare "…".
        if not name.strip("\u2026 "):
            return "Picked for You"
        # An emoji and an ellipsis ("🧭 {theme}") names nothing either: the row's stored name does.
        stored = " ".join(_PLACEHOLDER.sub("", self._names.get(slug, "")).split())
        return stored if any(char.isalnum() for char in stored) else "Picked for You"


def _breakdown(raw: dict, label) -> list[dict]:
    """Counts, sorted by what was actually watched.

    Sorting by rate is what put `1/31` above `3/103` — a single data point outranking three times the
    evidence. Watched count first, delivered as the tiebreak, so the list reads as "who is getting
    the most out of this".

    Still sorted on `watched`, not `finished`. Ranking by finished would bury every TV row under
    every movie row — a series is finished far less often than a film, for reasons that have nothing
    to do with how good the pick was. The split is shown per line so the difference is visible;
    it is deliberately not the sort key.
    """
    return sorted(
        (
            {**label(key), "delivered": d, "watched": w, "finished": f}
            for key, (d, w, f) in raw.items()
            if label(key) is not None
        ),
        key=lambda r: (r["watched"], r["delivered"]),
        reverse=True,
    )


def _requests_summary(session: Session, now: datetime, days: int | None) -> dict:
    """Requests that paid off: titles asked of Sonarr/Radarr that were LATER watched by someone.

    "Later" is the point: a title watched, then deleted from the library, then requested again has not paid
    off. So the watch is compared against `sent_at`, stamped once when the status flips to "sent".

    ``old_unwatched`` counts the titles nobody watched among those sent at least HIT_WINDOW_DAYS ago, over the
    same shifted window as :func:`_landing`: a title sent today has had no chance to arrive.

    `updated_at` is the fallback for rows sent before that column existed. It is a poor proxy — it has
    `onupdate`, so clearing an old title from the Sent log bumps it — but it is what those rows have,
    and it is no worse than the behaviour they already had.
    """

    def sent_time(row) -> datetime | None:
        return row.sent_at or row.updated_at

    all_sent = [
        (row.tmdb_id, row.media_type, when)
        for row in session.query(RequestCandidate).filter(RequestCandidate.status == "sent").all()
        if (when := sent_time(row)) is not None
    ]

    def sent_between(start: datetime | None, end: datetime | None = None) -> dict[tuple[int, str], datetime]:
        return {
            (tmdb_id, media): when
            for tmdb_id, media, when in all_sent
            if (start is None or when >= start) and (end is None or when < end)
        }

    span = timedelta(days=days) if days is not None else None
    matured_until = now - timedelta(days=HIT_WINDOW_DAYS)
    sent = sent_between(now - span if span else None)
    matured = sent_between(matured_until - span if span else None, matured_until)
    # SHARED rows count, like everywhere else that counts a WATCH. The question here is "did asking
    # for this title lead to someone watching it", and a shared row is how a title reaches most of
    # the server — a request that landed on the shared row and was watched off it paid off exactly as
    # much as one that landed in a personal row. Counting only `picks` undercounted it silently,
    # which is the same half-applied shape as the runs delta above it.
    watched_at_by_title: dict[tuple[int, str], datetime] = {}
    for query in (
        session.query(PickRow.tmdb_id, PickRow.media_type, func.max(PickRow.watched_at))
        .filter(PickRow.watched_at.isnot(None))
        .group_by(PickRow.tmdb_id, PickRow.media_type),
        session.query(SharedRowWatch.tmdb_id, SharedRowWatch.media_type, func.max(SharedRowWatch.watched_at))
        .filter(SharedRowWatch.watched_at.isnot(None))
        .group_by(SharedRowWatch.tmdb_id, SharedRowWatch.media_type),
    ):
        for tid, mt, watched in query.all():
            key = (tid, mt)
            # The LATEST across both, matching the `func.max` each side already applies. A title on
            # both a personal and a shared row is one thing that person watched.
            if key not in watched_at_by_title or watched > watched_at_by_title[key]:
                watched_at_by_title[key] = watched

    def paid_off(titles: dict[tuple[int, str], datetime]) -> int:
        return sum(
            1
            for key, sent_at in titles.items()
            if (watched := watched_at_by_title.get(key)) is not None and watched >= sent_at
        )

    return {
        "sent": len(sent),
        "pending": session.query(func.count(RequestCandidate.id)).filter_by(status="pending").scalar() or 0,
        "watched_after_sent": paid_off(sent),
        "old_unwatched": len(matured) - paid_off(matured),
    }


#: Below this, a start is "opened and closed" rather than "gave it a go". Two minutes of a film is a
#: different signal from forty, and collapsing them loses the one that says "wrong pick entirely".
BOUNCE_PERCENT = 5
#: How long a stopped watch is left alone before it may be called an abandonment.
#:
#: An outcome is not decided on percentage ALONE: with no notion of time, a film someone started this
#: evening and paused at 40% would be reported as given up at once, and so would a play still running.
#:
#: 24 hours because resuming the next evening is ordinary behaviour, and the report is read the
#: morning after. Anything inside the window reads as `watching` — an honest "not yet known" rather
#: than a verdict the data cannot support.
SETTLING_HOURS = 24


def _keys_of(plays) -> set[int]:
    """The Plex keys these plays name: the title's own, and its show's for an episode."""
    return {key for play in plays for key in (play.rating_key, play.show_rating_key) if key}


class _TitlesPlayed:
    """Which title each play was of, for one report.

    `tmdb_by_rating_key` reads every delivery record, however few keys it is asked for, and two parts of the report
    ask. The first answer covers ``also`` too, so the second doesn't read them again.
    """

    def __init__(self, session: Session, also: set[int] | None = None) -> None:
        self._session = session
        self._also = also or set()
        self._asked: set[int] = set()
        self._found: dict[int, tuple[int, str]] = {}

    def of(self, rating_keys: set[int]) -> dict[int, tuple[int, str]]:
        """{Plex key -> (tmdb_id, media_type)}, for these keys and any looked up before."""
        from shortlist.server.services.watching.events import tmdb_by_rating_key

        if missing := rating_keys - self._asked:
            missing |= self._also - self._asked
            self._found |= tmdb_by_rating_key(self._session, missing)
            self._asked |= missing
        return self._found


def _recent_sittings(session: Session, since: datetime) -> list:
    """Every sitting still open, or touched since then."""
    return (
        session.query(WatchSession.plex_account_id, WatchSession.rating_key, WatchSession.show_rating_key)
        .filter(or_(WatchSession.ended_at.is_(None), WatchSession.last_seen_at >= since))
        .all()
    )


def _recently_played(
    session: Session, since: datetime, user_id: int | None = None, titles: _TitlesPlayed | None = None
) -> set[tuple[int, int, str]]:
    """The `(user_id, tmdb_id, media_type)` titles playing now or last touched since then, for everyone or one person.

    `watch_sessions` rows carry a rating key, so titles are resolved through the same map the credit path uses
    rather than by guessing. `title_keys` reads the SHOW key too, because a pick for a series stores the show's key
    while playback reports the episode.

    `picks.watched_at` is pinned to the FIRST play and never moves, so settling from it alone would report "gave up"
    on someone who resumed tonight. On a real server 92% of resumes happen within an hour and 96% within six: the
    clock restarts on every touch. Older sittings can't change an outcome, and looking up every one takes seconds.
    """
    from shortlist.server.services.watching.events import title_keys

    by_account = {u.plex_account_id: u.id for u in session.query(User).all() if user_id is None or u.id == user_id}
    sittings = [s for s in _recent_sittings(session, since) if s.plex_account_id in by_account]
    tmdb_of = (titles or _TitlesPlayed(session)).of(_keys_of(sittings))
    return {
        (by_account[sitting.plex_account_id], tmdb_id, media_type)
        for sitting in sittings
        for tmdb_id, media_type in title_keys(sitting, tmdb_of)
    }


def resolve_outcomes(
    session: Session, since: datetime | None, user_id: int | None = None, titles: _TitlesPlayed | None = None
) -> dict[tuple[int, int, str], dict]:
    """One outcome per (person, title), resolved over ALL their rows — the single source for the split.

    A title has one pick row per run that delivered it, and those rows disagree by design: the stamps
    are bounded to rows delivered at or before the play, so a run firing afterwards leaves a row with a
    percentage and no credit. Independent "any row" scans over those rows produced two lies at once —
    one person-title counted as bounced AND dropped when two rows held different percentages, and a
    finished title reported as dropped when the credited row fell outside the window.

    So the outcome is decided once, in one place, from the whole set:

    * `finished` if ANY row has `finished_at` — regardless of window; finishing is not undone by time
    * otherwise `bounced`/`dropped` by the FURTHEST progress any row observed
    * otherwise `watching` — credited, but no live session ever said how far

    Windowed on the OBSERVATION: `watched_at` if there is one, else the EARLIEST delivery. Using the
    latest delivery meant an abandonment never aged out while the row kept re-delivering the title —
    a 60-day-old drop still counted in the 7-day window, beside a `watched` figure that had correctly
    aged it out.

    Args:
        user_id: Resolve this person's titles only, read as such from the database; None resolves everyone's.
        titles: The report's own lookup of which title a play was of, when it has one.
    """
    rows = session.query(
        PickRow.user_id,
        PickRow.tmdb_id,
        PickRow.media_type,
        PickRow.watched_at,
        PickRow.finished_at,
        PickRow.max_percent,
        PickRow.created_at,
        PickRow.title,
        PickRow.collection_slug,
        PickRow.library,
        # Every row with either one. As ranges, because SQLite reads all of `picks` for two IS NOT NULLs.
    ).filter(or_(PickRow.watched_at >= datetime.min, PickRow.max_percent >= 0))
    shared_rows = session.query(
        SharedRowWatch.user_id,
        SharedRowWatch.collection_slug,
        SharedRowWatch.tmdb_id,
        SharedRowWatch.media_type,
        SharedRowWatch.title,
        SharedRowWatch.watched_at,
        SharedRowWatch.finished_at,
        SharedRowWatch.max_percent,
    )
    if user_id is not None:
        rows = rows.filter(PickRow.user_id == user_id)
        shared_rows = shared_rows.filter(SharedRowWatch.user_id == user_id)

    out: dict[tuple[int, int, str], dict] = {}
    # Which delivery row `entry["row"]` currently comes from, as `(delivered_at, slug)`. Kept beside
    # the entry rather than inside it so the returned shape is unchanged — see the tie-break below.
    row_from: dict[tuple[int, int, str], tuple[datetime, str]] = {}
    for person, tmdb_id, media_type, watched, finished, percent, created, title, slug, library in rows:
        key = (person, tmdb_id, media_type)
        entry = out.setdefault(
            key,
            {
                "title": title,
                "media_type": media_type,
                "row": slug,
                "library": library,
                "watched_at": None,
                "finished_at": None,
                "percent": None,
                "first_delivered": None,
            },
        )
        if watched and (entry["watched_at"] is None or watched < entry["watched_at"]):
            entry["watched_at"] = watched
            entry["row"], entry["library"] = slug, library
            row_from[key] = (created, slug)
        elif (
            watched
            and watched == entry["watched_at"]
            # A TIE is the normal case here, not an edge: `_apply_outcomes` stamps the identical
            # `watched_at` onto every delivery row that was showing the title. With a strict `<` the
            # winner is whichever row the database happened to return first, and this query has no
            # ORDER BY — so the row label on the person's page and the recent-watches feed could differ
            # between two renders of the same data, which reads as the dashboard contradicting itself.
            #
            # Earliest delivery wins: the row that first put the title in front of them is the one
            # that earned the watch. Slug breaks a same-instant tie so the answer is total.
            and (created, slug) < row_from.get(key, (created, slug))
        ):
            entry["row"], entry["library"] = slug, library
            row_from[key] = (created, slug)
        if finished and (entry["finished_at"] is None or finished > entry["finished_at"]):
            entry["finished_at"] = finished
        if percent is not None and (entry["percent"] is None or percent > entry["percent"]):
            entry["percent"] = percent
        if entry["first_delivered"] is None or created < entry["first_delivered"]:
            entry["first_delivered"] = created

    # SHARED rows, folded into the same person-title outcome. They write no pick rows, so their
    # watches live in `shared_row_watches` (migration 0078) and were invisible to every figure here.
    # Folded in rather than counted separately BECAUSE this function's whole job is one outcome per
    # person-title: a title on both a personal row and a shared one is one thing they watched, and
    # two independent tallies would report it twice and could disagree about how it ended.
    for person, slug, tmdb_id, media_type, title, watched, finished, percent in shared_rows:
        key = (person, tmdb_id, media_type)
        entry = out.setdefault(
            key,
            {
                "title": title,
                "media_type": media_type,
                "row": slug,
                "library": "",
                "watched_at": None,
                "finished_at": None,
                "percent": None,
                # A shared row has no per-person delivery, so the credit itself is the only moment
                # this person can be said to have met the title. Left as the watch below.
                "first_delivered": None,
            },
        )
        if watched and (entry["watched_at"] is None or watched < entry["watched_at"]):
            entry["watched_at"] = watched
            row_from.pop(key, None)  # outright earlier, so later ties are between shared rows
            # The library is cleared with the row, not kept. A shared row is not in the personal row's
            # library, so keeping the old value would show a shared TV row as one in Movies.
            entry["row"], entry["library"] = slug, ""
        elif watched and watched == entry["watched_at"] and key not in row_from and slug < entry["row"]:
            # A personal row keeps a tie with a shared one, as in the recent-watches feed: it carries the
            # library. Between shared rows, which have no per-person delivery time, slug alone is the
            # rule — arbitrary, but STABLE.
            entry["row"], entry["library"] = slug, ""
        if finished and (entry["finished_at"] is None or finished > entry["finished_at"]):
            entry["finished_at"] = finished
        if percent is not None and (entry["percent"] is None or percent > entry["percent"]):
            entry["percent"] = percent
        if entry["first_delivered"] is None and watched:
            entry["first_delivered"] = watched

    settled_before = datetime.now(UTC) - timedelta(hours=SETTLING_HOURS)
    recent = _recently_played(session, settled_before, user_id, titles)
    resolved: dict[tuple[int, int, str], dict] = {}
    for key, entry in out.items():
        # A percentage with no credit anywhere is not an outcome. `_apply_outcomes` stamps
        # `max_percent` onto EVERY delivery row of a title, bounded by nothing, which is safe only
        # while some other row carries the credit. Delete the credited row and clear its history
        # (the one destructive action on the dashboard) and the percentage outlives it — leaving an
        # abandonment with no start, and a Bounced tile reading higher than the Watched tile above it.
        if entry["watched_at"] is None and entry["finished_at"] is None:
            continue
        observed = entry["watched_at"] or entry["first_delivered"]
        if since is not None and observed is not None and observed < since:
            continue
        if entry["finished_at"] is not None:
            entry["outcome"] = "finished"
        elif entry["percent"] is None:
            entry["outcome"] = "watching"
        elif key in recent or entry["watched_at"] >= settled_before:
            # Too early to call it. Playback is either still open, or stopped so recently that
            # resuming tonight is the ordinary thing to expect — see `SETTLING_HOURS`. Reporting
            # "gave up" here is a verdict the data does not support, and it is the loudest thing the
            # dashboard says about a pick.
            entry["outcome"] = "watching"
        else:
            entry["outcome"] = "bounced" if entry["percent"] < BOUNCE_PERCENT else "dropped"
        resolved[key] = entry
    return resolved


def _engagement_split(session: Session, since: datetime | None, titles: _TitlesPlayed) -> tuple[int, int]:
    """(bounced, dropped) — started and abandoned, split by how far they got.

    Both come off :func:`resolve_outcomes`, so they are mutually exclusive by construction and cannot
    disagree with the detail page that reads the same function.
    """
    outcomes = [e["outcome"] for e in resolve_outcomes(session, since, titles=titles).values()]
    return outcomes.count("bounced"), outcomes.count("dropped")


def _title_art(session: Session, keys: set[tuple[int, str]], history_of: dict[tuple[int, str], set[int]]) -> dict:
    """{(tmdb_id, media_type): (rating_key, year)} for the dashboard's poster and year, 0/None when unknown.

    A delivered pick carries both, but a title reached only through a shared row has no pick at all —
    shared rows write none — so its Plex key comes from watch history: that of anyone who watched one of
    these titles (`history_of` names them). Not per title, on purpose: Plex ratingKeys are server-wide,
    so any history row for the title points at the same artwork, and narrowing further buys nothing.
    A key of 0 or below is no key — the watch cache stores `-tmdb_id` when a source gave none.
    """
    if not keys:
        return {}
    ids = {tmdb_id for tmdb_id, _mt in keys}
    art: dict[tuple[int, str], tuple[int, int | None]] = {}
    for tmdb_id, media_type, rating_key, year in (
        session.query(PickRow.tmdb_id, PickRow.media_type, func.max(PickRow.rating_key), func.max(PickRow.year))
        .filter(PickRow.tmdb_id.in_(ids))
        .group_by(PickRow.tmdb_id, PickRow.media_type)
    ):
        if (tmdb_id, media_type) in keys:
            art[(tmdb_id, media_type)] = (rating_key if rating_key and rating_key > 0 else 0, year)
    missing = {key for key in keys if not art.get(key, (0, None))[0]}
    watchers = {uid for key in missing for uid in history_of.get(key, set())}
    if missing and watchers:
        for tmdb_id, media_type, rating_key, year in (
            session.query(
                WatchedTitle.tmdb_id,
                WatchedTitle.media_type,
                func.max(WatchedTitle.rating_key),
                func.max(WatchedTitle.year),
            )
            .filter(
                WatchedTitle.tmdb_id.in_({tmdb_id for tmdb_id, _mt in missing}),
                WatchedTitle.user_id.in_(watchers),
                WatchedTitle.rating_key > 0,
            )
            .group_by(WatchedTitle.tmdb_id, WatchedTitle.media_type)
        ):
            key = (tmdb_id, media_type)
            if key in missing and rating_key:
                art[key] = (rating_key, art.get(key, (0, None))[1] or year)
    return art


def _delivered_name(breakdown: list[dict] | None, slug: str, library_key: str) -> str:
    """What one person's row was called on Plex, from their run's record; "" when that is not on record."""
    return next(
        (
            entry.get("row_title") or ""
            for entry in breakdown or []
            if entry.get("row_slug") == slug and str(entry.get("library_key")) == library_key
        ),
        "",
    )


def picks_with_delivered_names(session: Session, pick_ids) -> list[tuple[PickRow, str]]:
    """Each of these picks (ids, or a select of them) with `_delivered_name` of its row."""
    query = (
        session.query(PickRow, RunUser.breakdown)
        .outerjoin(RunUser, and_(RunUser.run_id == PickRow.run_id, RunUser.user_id == PickRow.user_id))
        .filter(PickRow.id.in_(pick_ids))
    )
    return [(pick, _delivered_name(breakdown, pick.collection_slug, pick.section_key)) for pick, breakdown in query]


def _shared_delivered_names(session: Session, lines: list[dict]) -> list[str]:
    """What each shared-row line's row was called when its title was watched; "" when no run is left to say."""
    nights = (
        session.query(RunSharedRow.run_id, RunSharedRow.collection_slug, RunSharedRow.delivered_at)
        .join(Run, Run.id == RunSharedRow.run_id)
        .filter(
            RunSharedRow.collection_slug.in_({line["_shared_slug"] for line in lines}),
            RunSharedRow.delivered_at.isnot(None),
            # A night it was not due records an empty list.
            cast(RunSharedRow.breakdown, String) != "[]",
            Run.dry_run.is_(False),
        )
        .order_by(RunSharedRow.run_id.desc())
        .all()
    )
    # By delivery, not the run's start: the row keeps its old name on Plex until the run reaches it.
    seen_on = [
        next(((run, slug) for run, slug, at in nights if slug == line["_shared_slug"] and at <= line["_at"]), None)
        for line in lines
    ]
    breakdowns = {
        (run, slug): breakdown
        for run, slug, breakdown in session.query(
            RunSharedRow.run_id, RunSharedRow.collection_slug, RunSharedRow.breakdown
        ).filter(tuple_(RunSharedRow.run_id, RunSharedRow.collection_slug).in_({night for night in seen_on if night}))
    }
    return [
        next(
            (
                entry.get("row_title") or ""
                for entry in (breakdowns.get(night) if night else None) or []
                if any(
                    (pick.get("tmdb_id"), pick.get("media_type")) == (line["tmdb_id"], line["media_type"])
                    for pick in entry.get("picks") or []
                )
            ),
            "",
        )
        for line, night in zip(lines, seen_on, strict=True)
    ]


def _top_title_rows(
    session: Session, namer: RowNamer, keys: list[tuple[int, str]], since: datetime | None
) -> dict[tuple[int, str], list[str]]:
    """The names of the rows each of these titles was watched from, named as the recent feed names them.

    One row can be worded differently per person ("Because you watched ..."); it is still one row, and
    takes the report's general label then.
    """
    if not keys:
        return {}
    ids = {tmdb_id for tmdb_id, _mt in keys}
    seen: dict[tuple[int, str], dict[str, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
    newest = (
        select(func.max(PickRow.id))
        .where(PickRow.tmdb_id.in_(ids), *_watched_in(since))
        .group_by(PickRow.user_id, PickRow.tmdb_id, PickRow.media_type, PickRow.collection_slug, PickRow.section_key)
    )
    for pick, name in picks_with_delivered_names(session, newest):
        seen[(pick.tmdb_id, pick.media_type)][pick.collection_slug].append((name, pick.library))
    shared = [
        {"tmdb_id": w.tmdb_id, "media_type": w.media_type, "_shared_slug": w.collection_slug, "_at": w.watched_at}
        for w in session.query(SharedRowWatch).filter(SharedRowWatch.tmdb_id.in_(ids), *_shared_watched_in(since))
    ]
    if shared:
        for entry, name in zip(shared, _shared_delivered_names(session, shared), strict=True):
            seen[(entry["tmdb_id"], entry["media_type"])][entry["_shared_slug"]].append((name, ""))

    out: dict[tuple[int, str], list[str]] = {}
    for key in keys:
        names: list[str] = []
        for slug, lines in sorted(seen.get(key, {}).items()):
            worded = {name or namer.label(slug, library) for name, library in lines}
            if len(worded) > 1:
                worded = {namer.label(slug, library) for _name, library in lines}
            names.extend(sorted(worded))
        out[key] = list(dict.fromkeys(names))
    return out


def _latest_plays(
    session: Session, users: list[User], since: datetime | None, titles: _TitlesPlayed
) -> dict[tuple[int, int, str], datetime]:
    """The newest play of each title these people made since then, keyed `(user_id, tmdb_id, media_type)`.

    From the play log and live sessions. A transferred watch is someone else's play, copied over.
    """
    from shortlist.server.services.watching.events import NOT_THEIR_PLAY, title_keys

    by_account = {u.plex_account_id: u.id for u in users}
    plays = []
    for model, when, filters in (
        (WatchEvent, WatchEvent.viewed_at, [WatchEvent.source.not_in(NOT_THEIR_PLAY)]),
        (WatchSession, WatchSession.started_at, []),
    ):
        plays += (
            session.query(model.plex_account_id, model.rating_key, model.show_rating_key, func.max(when).label("at"))
            .filter(model.plex_account_id.in_(by_account), *filters, *_in_period(when, since))
            .group_by(model.plex_account_id, model.rating_key, model.show_rating_key)
            .all()
        )
    tmdb_of = titles.of(_keys_of(plays))
    latest: dict[tuple[int, int, str], datetime] = {}
    for play in plays:
        for tmdb_id, media_type in title_keys(play, tmdb_of):
            key = (by_account[play.plex_account_id], tmdb_id, media_type)
            latest[key] = max(latest.get(key, play.at), play.at)
    return latest


def _recent_watches(
    session: Session,
    users: dict[int, User],
    namer: RowNamer,
    since: datetime | None,
    titles: _TitlesPlayed | None = None,
) -> list[dict]:
    """The recent-watches feed: one line per (person, title), newest play first.

    A title is listed once a row has been credited with it, at any time, and dated by that person's latest
    play of it: a series credited months ago with an episode played last night is last night's news. The
    credit itself, and every other figure, stays on the first play.

    NOT one line per pick row. A title re-recommended over several runs has one pick row per run, and the
    watch-sync stamps the same watched_at on every one of them. Credit the newest delivery (its
    row/library label is the current one).

    One watch came from one row, so it carries the name that row had on Plex ("Movies Like Dune",
    "Christmas Movies"). `namer`'s label, which has to stand for every person and season, is the
    fallback once the run that says so is gone.
    """
    # `finished` is aggregated over the SAME group as `watched`, not read off the credited pick row.
    # The two are stamped by different passes, possibly on a later night and onto a different delivery
    # of the same title, so taking it from `pick_id` alone would report "started" for a series the person
    # demonstrably finished.
    personal = {
        (row.user_id, row.tmdb_id, row.media_type): row
        for row in session.query(
            PickRow.user_id,
            PickRow.tmdb_id,
            PickRow.media_type,
            func.max(PickRow.id).label("pick_id"),
            func.max(PickRow.watched_at).label("watched"),
            func.max(PickRow.finished_at).label("finished"),
        )
        .filter(*_watched_in(None))
        .group_by(PickRow.user_id, PickRow.tmdb_id, PickRow.media_type)
    }
    # SHARED rows belong in this feed too: a shared row recommends. They write no pick rows.
    shared_credit: dict[tuple[int, int, str], SharedRowWatch] = {}
    for watch in (
        session.query(SharedRowWatch)
        .filter(SharedRowWatch.watched_at.isnot(None))
        .order_by(SharedRowWatch.watched_at.desc())
    ):
        shared_credit.setdefault((watch.user_id, watch.tmdb_id, watch.media_type), watch)

    latest = {key: watch.watched_at for key, watch in shared_credit.items()}
    for key, row in personal.items():
        latest[key] = max(latest.get(key, row.watched), row.watched)
    # A play older than the 20th newest credit cannot change which lines are shown or their times, so
    # the play log is only read from there.
    credits = sorted(latest.values(), reverse=True)
    floor = credits[RECENT_LIMIT - 1] if len(credits) >= RECENT_LIMIT else None
    cutoff = max((at for at in (since, floor) if at is not None), default=None)
    credited_people = [users[uid] for uid in {uid for uid, _t, _m in latest} if uid in users]
    for key, at in _latest_plays(session, credited_people, cutoff, titles or _TitlesPlayed(session)).items():
        if key in latest:
            latest[key] = max(latest[key], at)
    # One line per person and title, even when both a personal and a shared row carried it.
    shown = sorted(
        (key for key, at in latest.items() if since is None or at >= since),
        key=lambda key: (latest[key], key),
        reverse=True,
    )[:RECENT_LIMIT]

    def line(key: tuple[int, int, str], **fields) -> dict:
        user_id, tmdb_id, media_type = key
        user = users.get(user_id)
        return {
            # The identity travels WITH the line and is stripped at the end: two removed accounts both
            # render as "unknown".
            "_key": key,
            # None when the person has left the server — their watches stay on record, so the feed
            # still renders the line, it just has nowhere to send you.
            "user_id": user.id if user else None,
            "username": user.username if user else "unknown",
            "display_name": user.display_name if user else "unknown",
            "media_type": media_type,
            "tmdb_id": tmdb_id,
            "watched_at": iso_utc(latest[key]),
            **fields,
        }

    shown_ids = [personal[key].pick_id for key in shown if key in personal]
    picks = {pick.id: (pick, name) for pick, name in picks_with_delivered_names(session, shown_ids)}
    feed = []
    for key in shown:
        # The personal line wins over a shared one: it carries the library and the seed that produced it.
        if key in personal:
            pick, delivered = picks[personal[key].pick_id]
            finished = personal[key].finished
            feed.append(
                line(
                    key,
                    title=pick.title,
                    rating_key=pick.rating_key or 0,
                    year=pick.year,
                    row=delivered or namer.label(pick.collection_slug, pick.library),
                    library=pick.library,
                    seed_title=pick.seed_title or "",
                    finished_at=iso_utc(finished) if finished else None,
                )
            )
            continue
        watch = shared_credit[key]
        feed.append(
            line(
                key,
                title=watch.title,
                rating_key=0,
                year=None,
                row=namer.label(watch.collection_slug, ""),
                # The row's name is looked up as of the credit, not of a later rewatch.
                _shared_slug=watch.collection_slug,
                _at=watch.watched_at,
                library="",
                seed_title="",
                finished_at=iso_utc(watch.finished_at) if watch.finished_at else None,
            )
        )
    shared = [row for row in feed if "_shared_slug" in row]
    if shared:
        for row, name in zip(shared, _shared_delivered_names(session, shared), strict=True):
            row["row"] = name or row["row"]
    # A shared-row line has no pick to take a poster key or year from; fill both from what is on record.
    unfilled = [row for row in feed if not row["rating_key"]]
    if unfilled:
        history_of: dict[tuple[int, str], set[int]] = {}
        for row in unfilled:
            history_of.setdefault((row["tmdb_id"], row["media_type"]), set()).add(row["_key"][0])
        art = _title_art(session, set(history_of), history_of)
        for row in unfilled:
            rating_key, year = art.get((row["tmdb_id"], row["media_type"]), (0, None))
            row["rating_key"], row["year"] = rating_key, row["year"] or year
    return [{k: v for k, v in row.items() if not k.startswith("_")} for row in feed]


def cached_effectiveness(session: Session, window: str, *, next_watch_sync: str | None = None) -> dict:
    """:func:`effectiveness`, served from the short-lived cache when a fresh result exists.

    `next_watch_sync` comes from the scheduler (this layer has no app state), and the live-listener status
    from the settings table; both are added to ``watching.sync`` on every request, never cached.
    """
    if window not in WINDOWS:
        window = DEFAULT_WINDOW
    report = get_cached_report(window)
    if report is None:
        generation = current_generation()
        report = effectiveness(session, window)
        store_report(window, report, generation)
    store = SettingsStore(session)
    report["watch_sync"]["next"] = next_watch_sync
    report["watch_sync"]["live_since"] = store.get(STREAM_CONNECTED_KEY)
    report["watch_sync"]["live_down_since"] = store.get(STREAM_DOWN_SINCE_KEY)
    return report


def effectiveness(session: Session, window: str) -> dict:
    """The dashboard tracking report for one window.

    Args:
        session: An open session. Every read happens inside it — computing any of this after the
            session closed silently re-opened a transaction nothing then closed, leaking one
            connection per dashboard load against a bounded pool.
        window: One of :data:`WINDOWS`; anything else falls back to :data:`DEFAULT_WINDOW`.

    Returns:
        Headline counts for the window with their change vs the previous equal period, the landing
        rate over a matured cohort, watch momentum, per-user and per-row breakdowns, the titles
        landing best, requests that paid off, and a recent-watches feed.
    """
    if window not in WINDOWS:
        window = DEFAULT_WINDOW
    days = WINDOWS[window]
    now = datetime.now(UTC)

    # The current period is [since, now); the previous is [prev_since, since). Both are None for
    # "all", which has no previous period and therefore no deltas.
    since = now - timedelta(days=days) if days is not None else None
    prev_since = now - timedelta(days=2 * days) if days is not None else None

    first_pick_at = session.query(func.min(PickRow.created_at)).scalar()
    first_pick = iso_utc(first_pick_at)
    # A previous period that reaches back before Shortlist was RUNNING is not a comparison: it is one against an
    # app that was not installed, and it reads as growth: a count of nothing is a truthful 0.
    #
    # Anchored on the earliest RUN as well as the earliest pick, and it must stay that way: the runs
    # delta is computed from this same flag, and a run that picked nothing for nobody still means the
    # app was installed. Anchoring on picks alone would suppress a runs comparison that is perfectly
    # fair on a server whose first night produced no picks.
    started_running = _earliest(first_pick_at, session.query(func.min(Run.started_at)).scalar())
    comparable = _period_is_comparable(started_running, prev_since)
    per_user_raw = _counts(session, PickRow.user_id, _TITLE, since, SharedRowWatch.user_id, _SHARED_TITLE)
    # A row that targets >1 library is one Plex collection PER library, so it's tracked per
    # (row, library) — each library gets its own delivered/watched line, keyed (slug, section, library).
    per_row_raw = _counts(
        session,
        [PickRow.collection_slug, PickRow.section_key, PickRow.library],
        _PERSON_TITLE,
        since,
        # A shared row has no per-library split: it is ONE collection, so its line is keyed with empty
        # section and library, which `RowNamer.label` renders from the row's own name.
        [SharedRowWatch.collection_slug, literal("").label("section_key"), literal("").label("library")],
        _SHARED_PERSON_TITLE,
    )

    watched_now = _watched_count(session, since)
    finished_now = _finished_count(session, since)
    watchers_now = _watchers_count(session, since, enabled_only=True)
    watched_prev = _watched_count(session, prev_since, since) if comparable else None
    watchers_prev = _watchers_count(session, prev_since, since, enabled_only=True) if comparable else None

    delivered_now = _count_all_titles(session, _PLAYABLE, *_in_period(PickRow.created_at, since))
    landing = _landing(session, now, days)
    viewing_share = _viewing_share(session, since)

    # SHARED rows are folded in like everywhere else that counts a WATCH: the chart sits under the
    # Watched tile, and a bar that omitted what the tile counted would read as a number failing to add up.
    first_watch_at = _earliest(
        session.query(func.min(PickRow.watched_at)).scalar(),
        session.query(func.min(SharedRowWatch.watched_at)).scalar(),
    )
    first_on_record = _earliest(first_pick_at, first_watch_at)
    trend_unit, buckets = _trend_buckets(
        now.astimezone().date(),
        days,
        first_on_record.astimezone().date() if first_on_record else None,
        since.astimezone().date() if since else None,
    )
    trend_counts = _trend_counts(session, since, trend_unit)

    store = SettingsStore(session)
    last_watch_sync = store.get("report.watch_synced_at")  # when the daily job last ran
    users = {u.id: u for u in session.query(User).all()}
    namer = RowNamer(session, store.get("row.name_template") or DEFAULT_ROW_TEMPLATE)

    # Reach: who's actually covered. `users_enabled`/`rows_enabled` describe the server as it is
    # NOW, so they are deliberately not windowed — "3 of 11 people" only reads if 11 is current.
    users_enabled = session.query(func.count(User.id)).filter(*BUILT_FOR).scalar() or 0
    got_picks = {
        uid for (uid,) in session.query(PickRow.user_id).distinct().filter(*_in_period(PickRow.created_at, since))
    }
    users_with_picks = len(got_picks)
    # Computed here, from the SAME window and the same people, rather than left to the caller as
    # `users_with_picks - users_watched`. Those two are differently scoped: `users_watched` counts
    # anyone who watched in the window, including someone whose pick was delivered LAST month and
    # someone the owner has since disabled. Subtracting them could reach zero while people who got
    # picks this week had watched nothing — the dashboard then printing "everyone who got a pick
    # watched something", which was false and unfalsifiable from the numbers beside it.
    watched_in_window = {uid for (uid,) in session.query(PickRow.user_id).distinct().filter(*_watched_in(since))} | {
        uid for (uid,) in session.query(SharedRowWatch.user_id).distinct().filter(*_shared_watched_in(since))
    }
    users_idle = len(got_picks - watched_in_window)
    rows_enabled = session.query(func.count(Collection.id)).filter(Collection.enabled.is_(True)).scalar() or 0

    # Runs. `total` stays all-time (it is the odometer); `in_window` is what the delta is about.
    counted = FULL_RUN
    runs_total = session.query(func.count(Run.id)).filter(counted).scalar() or 0
    runs_in_window = session.query(func.count(Run.id)).filter(counted, *_in_period(Run.started_at, since)).scalar() or 0
    # `comparable`, not `since`: a runs delta against a period with no app in it is the same misleading arrow.
    runs_prev = (
        session.query(func.count(Run.id)).filter(counted, *_in_period(Run.started_at, prev_since, since)).scalar() or 0
        if comparable
        else None
    )
    last_run = session.query(Run).filter(counted, Run.status.in_(("ok", "error"))).order_by(Run.id.desc()).first()
    errors_last = (
        session.query(func.count(RunUser.user_id))
        .filter(RunUser.run_id == last_run.id, RunUser.status == "error")
        .scalar()
        if last_run
        else 0
    )

    requests = _requests_summary(session, now, days)

    # The titles landing best: most distinct watchers among titles watched in the window. Shared rows
    # count — a title everyone found through the shared row is exactly what "landing best" means.
    top_watchers = _grouped_union(
        session,
        [PickRow.tmdb_id, PickRow.media_type],
        PickRow.user_id,
        _watched_in(since),
        [SharedRowWatch.tmdb_id, SharedRowWatch.media_type],
        SharedRowWatch.user_id,
        _shared_watched_in(since),
    )
    top_keys = _rank_titles(top_watchers, 8)

    # Display titles for THOSE EIGHT only: grouping the whole of `picks` for a full title map costs a GROUP BY
    # over every pick on each render, for eight strings.
    titles: dict[tuple[int, str], str] = {}
    wanted = [key for key, _ in top_keys]
    if wanted:
        # Type dropped ON PURPOSE, the one place in this feature that does it. This is a WIDENING
        # filter, not a key: it narrows the scan to eight ids, and the exact `(tmdb_id, media_type)`
        # tuple is what indexes `titles` and what `titles.get(key)` reads back. A movie and a show
        # sharing an id costs one extra row that matches no key — never a wrong title.
        ids = {tmdb_id for tmdb_id, _mt in wanted}
        for tmdb_id, media_type, title in (
            session.query(SharedRowWatch.tmdb_id, SharedRowWatch.media_type, func.max(SharedRowWatch.title))
            .filter(SharedRowWatch.tmdb_id.in_(ids))
            .group_by(SharedRowWatch.tmdb_id, SharedRowWatch.media_type)
        ):
            titles[(tmdb_id, media_type)] = title
        for tmdb_id, media_type, title in (
            session.query(PickRow.tmdb_id, PickRow.media_type, func.max(PickRow.title))
            .filter(PickRow.tmdb_id.in_(ids))
            .group_by(PickRow.tmdb_id, PickRow.media_type)
        ):
            # A pick row's title wins — it is the delivered one — but only when it HAS one. Overwriting
            # unconditionally blanked the name of any title whose pick rows carry an empty string,
            # leaving a nameless line in "Titles landing best".
            if title:
                titles[(tmdb_id, media_type)] = title
    top_rows = [(key[0], key[1], titles.get(key, ""), watchers) for key, watchers in top_keys]
    top_names = _top_title_rows(session, namer, wanted, since)

    # Who watched each of those eight, newest first — faces beside the count. Windowed exactly like the
    # count it sits beside, and over the same two sources, so the faces are always a subset of it.
    latest_watch: dict[tuple[int, str], dict[int, datetime]] = {}
    if wanted:
        ids = {tmdb_id for tmdb_id, _mt in wanted}
        for tmdb_id, media_type, user_id, at in (
            *session.query(PickRow.tmdb_id, PickRow.media_type, PickRow.user_id, PickRow.watched_at).filter(
                PickRow.tmdb_id.in_(ids), *_watched_in(since)
            ),
            *session.query(
                SharedRowWatch.tmdb_id, SharedRowWatch.media_type, SharedRowWatch.user_id, SharedRowWatch.watched_at
            ).filter(SharedRowWatch.tmdb_id.in_(ids), *_shared_watched_in(since)),
        ):
            per_title = latest_watch.setdefault((tmdb_id, media_type), {})
            per_title[user_id] = max(per_title.get(user_id, at), at)
    top_art = _title_art(
        session, set(wanted), {key: set(who) for key, who in latest_watch.items() if key in set(wanted)}
    )

    def watcher_sample(key: tuple[int, str]) -> list[dict]:
        newest = sorted(latest_watch.get(key, {}).items(), key=lambda item: item[1], reverse=True)
        return [{"id": uid, "name": users[uid].display_name if uid in users else "unknown"} for uid, _at in newest[:3]]

    per_user = _breakdown(
        per_user_raw,
        lambda uid: (
            {
                # The id, so the dashboard can link a name to that person's page. Every other field
                # here is for display; this one is the address.
                "id": uid,
                "username": users[uid].username,
                "display_name": users[uid].display_name,  # nickname → Tautulli → username
                "slug": users[uid].slug,
                # Disabled people keep their history, but are not who the dashboard counts "of N".
                "enabled": users[uid].enabled,
            }
            if uid in users
            else None
        ),
    )
    per_row = _breakdown(
        per_row_raw,
        lambda key: {
            "slug": key[0],
            "section_key": key[1],
            "library": key[2],
            "name": namer.label(key[0], key[2]),
            # History from a row that no longer exists. Flagged so the UI can collapse it out of the
            # way rather than showing it as another nameless copy of the default row.
            "deleted": namer.template(key[0]) is None,
        },
    )
    # The keys `_engagement_split` will ask for, so that both questions are one read.
    titles = _TitlesPlayed(session, also=_keys_of(_recent_sittings(session, now - timedelta(hours=SETTLING_HOURS))))
    recent = _recent_watches(session, users, namer, since, titles)
    bounced_now, dropped_now = _engagement_split(session, since, titles)

    return {
        "window": window,
        "window_days": days,
        "since": iso_utc(since) if since else None,
        # The oldest pick on record. Without it the window selector looks broken on a young install:
        # every window covers all of the data, so the numbers are identical whichever you press, and
        # a control that visibly does nothing reads as a bug. The UI uses this to say why.
        "first_pick": first_pick,
        "overall": {
            "delivered": delivered_now,
            "watched": watched_now,
            "watched_prev": watched_prev,
            "watched_delta": _delta(watched_now, watched_prev),
            # Of the watched, the ones they saw out. `watched - finished` is the middle state — a
            # series they are into but have not finished — which has no column of its own because it
            # is a difference, not a third independent count.
            #
            # NO period-over-period delta, deliberately, unlike every other headline here. `watched`
            # is windowed on the watch event, which is complete the instant it happens, so comparing
            # two periods is fair. `finished` is not: this window's picks are counted as finished AS
            # OF NOW, while the previous window's have had a whole extra period to complete, and a
            # series takes weeks to finish. On a server behaving perfectly steadily — 10 picks a day,
            # half eventually finished, a 20-day lag — that asymmetry renders as
            # "finished 50, previous 150, down 100" for ever. A number that reports a permanent
            # decline on a system that is not changing is worse than no number: it is the one figure
            # on this page someone would act on. Measuring the change honestly needs a matured-cohort
            # comparison (what `landing` does), not a shifted window.
            "finished": finished_now,
            # The engagement split, which `watched` alone cannot draw. A pick nobody opened and a pick
            # someone played for three minutes and abandoned are both "not watched" to Plex's flag,
            # and they say opposite things about the recommendation: one never got their attention,
            # the other got it and lost it. `max_percent` comes from live sessions, so it is NULL for
            # anything we did not watch happen — those count as neither, rather than as 0%.
            "bounced": bounced_now,
            "dropped": dropped_now,
            "median_days_to_watch": _median_days_to_watch(session, since),
            "landing": landing,
            "viewing_share": viewing_share,
        },
        # `cached_effectiveness` adds the live half.
        "watch_sync": {"last": last_watch_sync},
        "coverage": {
            "users_enabled": users_enabled,
            "users_total": len(users),
            "users_with_picks": users_with_picks,
            #: Got a pick in this window and watched none of it. NOT `users_with_picks -
            #: users_watched`; see above for why that subtraction lies.
            "users_idle": users_idle,
            "users_watched": watchers_now,
            "users_watched_delta": _delta(watchers_now, watchers_prev),
            "rows_enabled": rows_enabled,
        },
        "runs": {
            "total": runs_total,
            "in_window": runs_in_window,
            "in_window_delta": _delta(runs_in_window, runs_prev),
            "last_finished": iso_utc(last_run.finished_at) if last_run else None,
            "last_status": last_run.status if last_run else None,
            "errors_last": errors_last or 0,
        },
        "requests": requests,
        #: Whether anything has ever been watched, whatever the window: the trend and feed are windowed.
        "ever_watched": first_watch_at is not None,
        "trend_unit": trend_unit,
        "trend": [
            {"start": bucket.isoformat(), "watched": watched, "finished": finished}
            for bucket in buckets
            for watched, finished in [trend_counts.get(bucket.isoformat(), (0, 0))]
        ],
        "per_user": per_user,
        "per_row": per_row,
        "top_titles": [
            {
                "tmdb_id": tid,
                "media_type": mt,
                "title": ttl,
                "watchers": n,
                "rating_key": top_art.get((tid, mt), (0, None))[0],
                "year": top_art.get((tid, mt), (0, None))[1],
                "watcher_sample": watcher_sample((tid, mt)),
                "rows": top_names[(tid, mt)],
            }
            for tid, mt, ttl, n in top_rows
        ],
        "recent": recent,
    }


def shared_delivery_filters_for(slugs: list[str]) -> tuple:
    """The `RunSharedRow` records that prove a shared row reached Plex: its own successful, real deliveries.

    The parent run may later report an error for a different row, so the shared row's own outcome is decisive.
    """
    return (
        RunSharedRow.collection_slug.in_(slugs),
        RunSharedRow.status == "ok",
        RunSharedRow.delivered_at.isnot(None),
        Run.dry_run.is_(False),
    )


def runs_that_built(slug: str):
    """SELECT of the ids of the runs that built a row, for the run list and the row's count of its runs.

    A per-person row leaves picks; a shared row writes none and leaves its own run record.
    """
    # Asked per run, which is one look in `ix_picks_run_row` each: listing the row's picks reads all of them, kept or
    # detached. An alias, or the subquery would take the runs of the query it is put in.
    built = aliased(Run)
    with_picks = select(built.id).where(
        exists(PickRow.id).where(PickRow.run_id == built.id, PickRow.collection_slug == slug)
    )
    shared = select(RunSharedRow.run_id).join(Run, Run.id == RunSharedRow.run_id)
    return with_picks.union(shared.where(*shared_delivery_filters_for([slug])))


def _delivery_span(session: Session, slugs: list[str]) -> dict[str, tuple[datetime, datetime]]:
    """``{slug: (first, last)}`` delivery of each row that has ever delivered.

    Per-person rows are dated by their picks. Shared rows write none: they are dated by `RunSharedRow`, and by
    the delivery snapshot for deliveries older than `RunSharedRow.delivered_at`. A snapshot is written only for
    confirmed, non-dry deliveries and survives run-log retention. A `legacy:` snapshot may carry a run's start
    time, so it cannot date a delivery.
    """
    span: dict[str, tuple[datetime, datetime]] = {}
    for slug in slugs:
        # Two reads, because SQLite takes a lone min or max from one end of the index and reads every pick of the
        # row to answer both at once.
        first, last = (
            session.query(end(PickRow.created_at)).filter(PickRow.collection_slug == slug).scalar()
            for end in (func.min, func.max)
        )
        if first is not None:
            span[slug] = (first, last)

    reads = (
        session.query(
            RunSharedRow.collection_slug,
            func.min(RunSharedRow.delivered_at),
            func.max(RunSharedRow.delivered_at),
        )
        .join(Run, Run.id == RunSharedRow.run_id)
        .filter(*shared_delivery_filters_for(slugs))
        .group_by(RunSharedRow.collection_slug),
        session.query(
            RowDeliverySnapshot.collection_slug,
            func.min(RowDeliverySnapshot.delivered_at),
            func.max(RowDeliverySnapshot.delivered_at),
        )
        .filter(
            RowDeliverySnapshot.collection_slug.in_(slugs),
            RowDeliverySnapshot.shared.is_(True),
            ~RowDeliverySnapshot.source_key.startswith("legacy:"),
        )
        .group_by(RowDeliverySnapshot.collection_slug),
    )
    for read in reads:
        for slug, first, last in read.all():
            if first is None:
                continue
            seen = span.get(slug, (first, last))
            span[slug] = (min(seen[0], first), max(seen[1], last))
    return span


def last_delivered(session: Session, slugs: list[str]) -> dict[str, datetime]:
    """When each row last delivered, keyed by slug; a row that never has is absent.

    The one answer for the Rows list and the row editor, so the two cannot disagree.
    """
    return {slug: last for slug, (_first, last) in _delivery_span(session, slugs).items()}


def row_effectiveness(session: Session, slug: str, now: datetime | None = None) -> dict:
    """Is ONE row working? The numbers the row editor shows beside that row's settings.

    Deliberately not a slice of ``effectiveness``: that report is ~30 queries (its own docstring says
    so, and it runs in a worker thread because it stalled the event loop) and computing all of it to
    print three numbers on a settings page is the wrong trade. This reads one row's history from the same
    columns and the same definitions, so the two can never disagree about what a "hit" is.

    The rate comes from a MATURED cohort — picks delivered at least ``HIT_WINDOW_DAYS`` ago, so all
    of them have had their chance. A pick's chance actually ends when its row drops it, which is
    usually sooner; this stays the conservative outer bound. Everything younger is counted in the
    all-time totals but kept
    out of the rate, because a row delivered last night has a 0% rate for no reason other than time,
    and a settings page that told someone their new row was failing would send them to change
    settings that were never the problem. `matured` is None until such a cohort exists, and the UI is
    expected to say "too early to tell" rather than render a zero.

    Args:
        session: Open DB session.
        slug: The row's ``collection_slug``, as stamped on its picks.
        now: Clock injection point for tests; defaults to the real UTC now.

    Returns:
        Delivered/watched counts all-time and over the matured cohort, a per-library split of that
        cohort (a row spanning two libraries genuinely performs differently in each), and when the
        row first delivered anything — which is what tells "never run" apart from "ran last night".
    """
    now = now or datetime.now(UTC)
    mine = [PickRow.collection_slug == slug]

    def counts(extra: list) -> tuple[int, int, int]:
        delivered = session.query(func.count(func.distinct(_PERSON_TITLE))).filter(*mine, *extra).scalar() or 0
        watched = (
            session.query(func.count(func.distinct(_PERSON_TITLE)))
            .filter(PickRow.watched_at.isnot(None), *mine, *extra)
            .scalar()
            or 0
        )
        finished = (
            session.query(func.count(func.distinct(_PERSON_TITLE)))
            # See `_finished_in`: finished is drawn inside watched, so the subset is enforced here.
            .filter(PickRow.finished_at.isnot(None), PickRow.watched_at.isnot(None), *mine, *extra)
            .scalar()
            or 0
        )
        return delivered, watched, finished

    delivered_all = counts([])[0]
    first, last = _delivery_span(session, [slug]).get(slug, (None, None))

    # SHARED rows, which write no `picks` at all. Without this the panel reported 0/0/0 and no first
    # delivery for a row the dashboard was crediting on the same data — and `first_delivered_at is
    # None` selects the copy "This row hasn't delivered anything yet", on the very page the owner
    # opens to judge that row.
    #
    # `delivered` is deliberately left alone, and so is the matured cohort below: a shared row is one
    # collection for the whole server, so there is no per-person delivery to count and therefore no
    # denominator. Watched and finished are real; a rate would not be.
    shared_watch = [SharedRowWatch.collection_slug == slug, SharedRowWatch.watched_at.isnot(None)]
    # A union, not a sum: a row whose build type changed holds both kinds of history, and one person and title
    # credited under each is still one.
    watched_all = _distinct_across_both(
        session, _PERSON_TITLE, [PickRow.watched_at.isnot(None), *mine], _SHARED_PERSON_TITLE, shared_watch
    )
    finished_all = _distinct_across_both(
        session,
        _PERSON_TITLE,
        [PickRow.finished_at.isnot(None), PickRow.watched_at.isnot(None), *mine],
        _SHARED_PERSON_TITLE,
        [SharedRowWatch.finished_at.isnot(None), *shared_watch],
    )
    # The list the panel's Runs tile links to selects with the same `runs_that_built`: a tile that says 40 above a
    # list of 11 is worse than no tile.
    # Both therefore count runs STILL ON RECORD: `runs.retention` prunes old runs and nulls the
    # picks' run_id (migration 0040, so picks outlive their run), and neither side pretends the
    # pruned ones are still there.
    runs = session.query(func.count(Run.id)).filter(Run.id.in_(runs_that_built(slug))).scalar() or 0

    matured_until = now - timedelta(days=HIT_WINDOW_DAYS)
    cohort = [_PLAYABLE, PickRow.created_at < matured_until]
    cohort_delivered, cohort_watched, cohort_finished = counts(cohort)

    per_library: list[dict] = []
    if cohort_delivered:
        rows = (
            session.query(
                PickRow.library,
                func.count(func.distinct(_PERSON_TITLE)),
                # COUNT(DISTINCT ...) skips NULLs, so an unwatched pick contributes nothing —
                # which is what makes one GROUP BY answer both halves of the ratio per library.
                func.count(func.distinct(case((PickRow.watched_at.isnot(None), _PERSON_TITLE)))),
                func.count(
                    func.distinct(
                        case(((PickRow.finished_at.isnot(None)) & (PickRow.watched_at.isnot(None)), _PERSON_TITLE))
                    )
                ),
            )
            .filter(*mine, *cohort)
            .group_by(PickRow.library)
            .all()
        )
        per_library = [
            {"library": lib or "", "delivered": d, "watched": w, "finished": f, "rate": _rate(w, d)}
            for lib, d, w, f in sorted(rows, key=lambda r: -r[1])
        ]

    return {
        "delivered": delivered_all,
        "watched": watched_all,
        "finished": finished_all,
        "runs": runs,
        "first_delivered_at": iso_utc(first) if first else None,
        "last_delivered_at": iso_utc(last) if last else None,
        "matured_days": HIT_WINDOW_DAYS,
        # None, not a zeroed dict: "no cohort yet" and "a cohort that landed nothing" are different
        # answers and the panel says different things about them.
        "matured": (
            {
                "delivered": cohort_delivered,
                "watched": cohort_watched,
                "finished": cohort_finished,
                "rate": _rate(cohort_watched, cohort_delivered),
                # No `finished_rate` here. The dashboard's landing card has one and renders it; this
                # panel shows the finished COUNT in its Watched tile and a per-library percentage
                # below, so a third figure was computed, serialised and read by nothing.
                "cohort_to": iso_utc(matured_until),
            }
            if cohort_delivered
            else None
        ),
        "per_library": per_library,
    }
