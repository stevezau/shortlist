"""The trend chart's days, weeks and months, and which row names a tied watch."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import PickRow, SharedRowWatch, User, WatchSession
from shortlist.server.services import report_service
from shortlist.server.services.report_service import resolve_outcomes
from tests.conftest import freeze_clock


@pytest.fixture
def sessions(seeded_sessions: sessionmaker):
    with seeded_sessions() as session:
        session.add(User(id=1, plex_account_id=100, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    yield seeded_sessions


@pytest.fixture
def local_zone(monkeypatch):
    """Sets the server's time zone, for both Python and SQLite (which asks the C library)."""

    def set_zone(name: str) -> ZoneInfo:
        monkeypatch.setenv("TZ", name)
        time.tzset()
        return ZoneInfo(name)

    yield set_zone
    monkeypatch.undo()
    time.tzset()


def _pick(tmdb_id: int, *, created: datetime, **fields) -> PickRow:
    return PickRow(
        user_id=1,
        tmdb_id=tmdb_id,
        media_type="movie",
        rating_key=tmdb_id,
        rank=1,
        collection_slug="picked",
        section_key="1",
        library="Movies",
        title=f"Film {tmdb_id}",
        created_at=created,
        **fields,
    )


TODAY = date(2026, 9, 23)  # a Wednesday


@pytest.mark.parametrize("days", [7, 30])
def test_a_short_window_is_one_bar_a_day_from_the_day_it_opens(days):
    unit, starts = report_service._trend_buckets(TODAY, days, date(2025, 1, 1), TODAY - timedelta(days=days))

    assert unit == "day"
    assert starts == [TODAY - timedelta(days=n) for n in range(days, -1, -1)]


def test_a_new_install_is_not_shown_days_from_before_it():
    assert report_service._trend_buckets(TODAY, 30, date(2026, 9, 21), TODAY - timedelta(days=30))[1] == [
        date(2026, 9, 21),
        date(2026, 9, 22),
        TODAY,
    ]


def test_ninety_days_is_weekly_from_the_week_the_window_opens():
    unit, starts = report_service._trend_buckets(TODAY, 90, date(2025, 1, 1), TODAY - timedelta(days=90))

    assert unit == "week"
    assert (starts[0], starts[-1]) == (date(2026, 6, 22), date(2026, 9, 21))
    assert len(starts) == 14


def test_a_new_install_is_not_shown_weeks_from_before_it():
    _unit, starts = report_service._trend_buckets(TODAY, 90, date(2026, 9, 2), TODAY - timedelta(days=90))

    assert starts == [date(2026, 8, 31), date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 21)]


def test_all_time_is_weekly_up_to_a_year():
    first = date(2026, 9, 21) - timedelta(weeks=51)
    unit, starts = report_service._trend_buckets(TODAY, None, first)

    assert (unit, len(starts)) == ("week", 52)


def test_all_time_past_a_year_of_weeks_is_monthly():
    first = date(2026, 9, 21) - timedelta(weeks=52)
    unit, starts = report_service._trend_buckets(TODAY, None, first)

    assert unit == "month"
    assert starts[0] == date(2025, 9, 1)
    assert starts[-1] == date(2026, 9, 1)
    assert len(starts) == 13


@pytest.mark.parametrize(("days", "unit"), [(7, "day"), (30, "day"), (90, "week"), (None, "week")])
def test_nothing_delivered_and_nothing_watched_draws_no_bars(days, unit):
    assert report_service._trend_buckets(TODAY, days, None) == (unit, [])


ZONES = ["Australia/Sydney", "America/New_York"]  # ahead of UTC, and behind it


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize(
    ("window", "late", "early", "bars"),
    [
        ("7", datetime(2026, 9, 21, 23, 30), datetime(2026, 9, 22, 0, 30), ("2026-09-21", "2026-09-22")),
        # Sunday night and Monday morning.
        ("90", datetime(2026, 9, 13, 23, 30), datetime(2026, 9, 14, 0, 30), ("2026-09-07", "2026-09-14")),
    ],
    ids=["days", "weeks"],
)
def test_a_watch_lands_on_its_own_local_day_and_week(
    sessions, monkeypatch, local_zone, zone, window, late, early, bars
):
    tz = local_zone(zone)
    freeze_clock(monkeypatch, report_service, datetime(2026, 9, 23, 12, tzinfo=UTC))
    with sessions() as session:
        made = datetime(2026, 9, 1, 12, tzinfo=UTC)
        session.add(_pick(1, created=made, watched_at=late.replace(tzinfo=tz)))
        session.add(_pick(2, created=made, watched_at=early.replace(microsecond=5, tzinfo=tz)))
        session.commit()
        trend = report_service.effectiveness(session, window)["trend"]

    assert {bar["start"]: bar["watched"] for bar in trend if bar["watched"]} == dict.fromkeys(bars, 1)


@pytest.mark.parametrize("zone", ZONES)
def test_months_are_cut_at_local_midnight(sessions, monkeypatch, local_zone, zone):
    tz = local_zone(zone)
    freeze_clock(monkeypatch, report_service, datetime(2026, 9, 23, 12, tzinfo=UTC))
    with sessions() as session:
        for tmdb_id, local in enumerate((datetime(2025, 8, 31, 23, 30), datetime(2025, 9, 1, 0, 30)), start=1):
            at = local.replace(tzinfo=tz)
            session.add(_pick(tmdb_id, created=at, watched_at=at))
        session.commit()
        report = report_service.effectiveness(session, "all")

    by_month = {bar["start"]: bar["watched"] for bar in report["trend"]}
    assert report["trend_unit"] == "month"
    assert (by_month["2025-08-01"], by_month["2025-09-01"]) == (1, 1)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("window", ["7", "30", "90"])
def test_a_watch_as_the_window_opens_has_a_bar(sessions, monkeypatch, local_zone, zone, window):
    """Both zones move their clocks inside the 90 days, so that window opens an hour off the wall-clock time."""
    local_zone(zone)
    now = datetime(2026, 12, 6, 13, 30, tzinfo=UTC)
    freeze_clock(monkeypatch, report_service, now)
    at = now - timedelta(days=int(window)) + timedelta(minutes=1)
    with sessions() as session:
        session.add(_pick(1, created=at - timedelta(days=30), watched_at=at))
        session.commit()
        report = report_service.effectiveness(session, window)

    assert sum(bar["watched"] for bar in report["trend"]) == report["overall"]["watched"] == 1


def test_months_add_up_the_watches_in_them(sessions, monkeypatch):
    freeze_clock(monkeypatch, report_service, datetime(2026, 9, 23, 12, tzinfo=UTC))
    with sessions() as session:
        # Midday, so the month is the same in any time zone.
        for tmdb_id, at in enumerate((datetime(2025, 8, 4), datetime(2026, 9, 2), datetime(2026, 9, 22)), start=1):
            at = at.replace(hour=12, tzinfo=UTC)
            session.add(_pick(tmdb_id, created=at, watched_at=at))
        session.commit()
        report = report_service.effectiveness(session, "all")

    by_month = {bar["start"]: bar["watched"] for bar in report["trend"]}
    assert report["trend_unit"] == "month"
    assert (by_month["2025-08-01"], by_month["2025-09-01"], by_month["2026-09-01"]) == (1, 0, 2)
    assert sum(by_month.values()) == report["overall"]["watched"]


def test_a_quiet_window_still_knows_something_was_once_watched(sessions):
    old = datetime.now(UTC) - timedelta(days=60)
    with sessions() as session:
        session.add(_pick(1, created=old, watched_at=old))
        session.commit()
        report = report_service.effectiveness(session, "7")

    assert report["ever_watched"] is True
    assert sum(bar["watched"] for bar in report["trend"]) == 0


def test_the_week_spanning_new_year_is_one_column(sessions):
    with sessions() as session:
        session.add(_pick(1, created=datetime(2026, 12, 28), watched_at=datetime(2026, 12, 31, 12)))
        session.add(_pick(2, created=datetime(2026, 12, 28), watched_at=datetime(2027, 1, 1, 12)))
        session.commit()
        by_week = report_service._grouped_union(
            session,
            [report_service._monday_of(PickRow.watched_at).label("week")],
            report_service._PERSON_TITLE,
            [PickRow.watched_at.isnot(None)],
            [report_service._monday_of(SharedRowWatch.watched_at).label("week")],
            report_service._SHARED_PERSON_TITLE,
            [SharedRowWatch.watched_at.isnot(None)],
        )

    assert by_week == {"2026-12-28": 2}


def test_the_report_draws_the_quiet_weeks(sessions):
    now = datetime.now(UTC)
    with sessions() as session:
        session.add(_pick(1, created=now - timedelta(weeks=3), watched_at=now - timedelta(weeks=3)))
        session.commit()
        trend = report_service.effectiveness(session, "all")["trend"]

    assert [week["watched"] for week in trend] == [1, 0, 0, 0]


@pytest.mark.parametrize("shared_slug", ["a_shared", "z_shared"], ids=["sorts-before", "sorts-after"])
def test_a_personal_row_keeps_a_watch_tied_with_a_shared_row(sessions, shared_slug):
    at = datetime.now(UTC) - timedelta(days=1)
    with sessions() as session:
        session.add(_pick(550, created=at - timedelta(days=3), watched_at=at))
        session.add(
            SharedRowWatch(
                user_id=1, collection_slug=shared_slug, tmdb_id=550, media_type="movie", title="Film", watched_at=at
            )
        )
        session.commit()
        entry = resolve_outcomes(session, None)[(1, 550, "movie")]

    assert (entry["row"], entry["library"]) == ("picked", "Movies")


def test_one_persons_outcomes_match_their_share_of_everyones(sessions):
    """The person's page resolves their titles alone. A play resolves through a rating key that only
    somebody else's pick records, so the key map must not be narrowed to the person."""
    now = datetime.now(UTC)
    with sessions() as session:
        session.add(User(id=2, plex_account_id=200, username="mike", slug="mike", user_type="shared"))
        session.add(_pick(550, created=now - timedelta(days=9), max_percent=40))
        session.flush()
        mine = session.query(PickRow).one()
        mine.rating_key, mine.watched_at = 0, now - timedelta(days=8)
        theirs = _pick(550, created=now - timedelta(days=9), watched_at=now - timedelta(days=8))
        theirs.user_id = 2
        session.add(theirs)
        session.add(
            WatchSession(
                plex_account_id=100,
                session_key="1",
                rating_key=550,
                media_type="movie",
                started_at=now,
                last_seen_at=now,
            )
        )
        session.commit()
        everyone = resolve_outcomes(session, None)
        alone = resolve_outcomes(session, None, user_id=1)

    assert alone == {key: entry for key, entry in everyone.items() if key[0] == 1}
    assert alone[(1, 550, "movie")]["outcome"] == "watching", "the open play was resolved to the title"


@pytest.mark.parametrize("window", ["90", "all"])
def test_a_title_watched_again_weeks_later_is_one_watch_in_the_bar_it_was_first_watched(sessions, monkeypatch, window):
    now = datetime(2026, 9, 23, 12, tzinfo=UTC)
    freeze_clock(monkeypatch, report_service, now)
    first, again = now - timedelta(days=30), now - timedelta(days=2)
    with sessions() as session:
        session.add_all(
            [
                _pick(1, created=now - timedelta(days=40), watched_at=first),
                _pick(1, created=now - timedelta(days=10), watched_at=again, finished_at=again),
                _pick(2, created=now - timedelta(days=10), watched_at=again),
                SharedRowWatch(
                    collection_slug="popular",
                    user_id=1,
                    tmdb_id=2,
                    media_type="movie",
                    title="Film 2",
                    watched_at=first,
                ),
            ]
        )
        session.commit()
        report = report_service.effectiveness(session, window)

    bars = {bar["start"]: (bar["watched"], bar["finished"]) for bar in report["trend"] if bar["watched"]}
    assert bars == {"2026-08-24": (2, 1)}
    assert (report["overall"]["watched"], report["overall"]["finished"]) == (2, 1)
