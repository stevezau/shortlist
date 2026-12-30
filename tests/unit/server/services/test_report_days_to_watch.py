"""The dashboard's typical time to watch: from a title joining someone's row to them first watching it.

It was an average from the first time the title was EVER recommended to them, which read 43 days on a server whose
rows change nightly: a title shown in spring and put back last week counted from spring.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import PickRow, SharedRowWatch, User
from shortlist.server.services import report_service
from shortlist.server.services.report_service import effectiveness
from tests.conftest import freeze_clock

NOW = datetime(2026, 8, 22, 12, 0, tzinfo=UTC)
#: On every delivery, never watched: what makes a delivery that lacks the title a delivery at all.
FILLER = 999


@pytest.fixture(autouse=True)
def _report_read_at_now(monkeypatch):
    freeze_clock(monkeypatch, report_service, NOW)


@pytest.fixture
def sessions(sessions: sessionmaker):
    with sessions() as session:
        session.add(User(id=1, plex_account_id=7, username="alex", slug="alex", enabled=True))
        session.add(User(id=2, plex_account_id=8, username="sam", slug="sam", enabled=True))
        session.commit()
    yield sessions


def deliver(
    sessions,
    days_ago: list[float],
    *titles: int,
    watched_ago: float | None = None,
    user_id: int = 1,
    slug: str = "picked",
    library: str = "Movies",
):
    """One row delivered on each of these days, holding these titles and the filler.

    `watched_ago` credits the titles the way crediting does: on every delivery up to the watch.
    """
    with sessions() as session:
        for days in days_ago:
            for rank, tmdb_id in enumerate((*titles, FILLER), start=1):
                credited = tmdb_id != FILLER and watched_ago is not None and days >= watched_ago
                session.add(
                    PickRow(
                        user_id=user_id,
                        tmdb_id=tmdb_id,
                        media_type="movie",
                        rating_key=tmdb_id,
                        rank=rank,
                        collection_slug=slug,
                        section_key=library,
                        library=library,
                        title=f"T{tmdb_id}",
                        # A delivery's picks are not always saved at the very same moment.
                        created_at=NOW - timedelta(days=days) + timedelta(milliseconds=rank),
                        watched_at=NOW - timedelta(days=watched_ago) if credited else None,
                    )
                )
        session.commit()


def days_to_watch(sessions, window: str = "30") -> float | None:
    with sessions() as session:
        return effectiveness(session, window)["overall"]["median_days_to_watch"]


def test_a_title_that_left_and_came_back_counts_from_when_it_came_back(sessions):
    deliver(sessions, [60, 59], 1, watched_ago=2)
    deliver(sessions, [58, 57, 6])
    deliver(sessions, [5, 4, 3], 1, watched_ago=2)

    assert days_to_watch(sessions) == 3


def test_a_title_kept_for_every_delivery_counts_from_the_first(sessions):
    deliver(sessions, [9])
    deliver(sessions, [8, 7, 6, 5], 1, watched_ago=2)

    assert days_to_watch(sessions) == 6


def test_a_weekly_row_keeps_its_title_between_deliveries(sessions):
    """Days pass with no delivery, but none that lacked the title."""
    deliver(sessions, [22, 15, 8], 1, watched_ago=2)

    assert days_to_watch(sessions) == 20


def test_other_rows_libraries_and_people_do_not_interrupt_a_stay(sessions):
    deliver(sessions, [8, 6], 1, watched_ago=2)
    deliver(sessions, [7], slug="gems")
    deliver(sessions, [7], library="Classics")
    deliver(sessions, [7], user_id=2)

    assert days_to_watch(sessions) == 6


def test_a_title_in_two_rows_counts_from_whichever_had_it_first(sessions):
    deliver(sessions, [4, 3], 1, watched_ago=2)
    deliver(sessions, [7, 5], 1, watched_ago=2, slug="gems")

    assert days_to_watch(sessions) == 5


def test_an_old_stay_in_another_library_of_the_row_is_not_where_it_joined(sessions):
    """Crediting stamps every library of the row, one that dropped the title long ago included."""
    deliver(sessions, [60, 59], 1, watched_ago=2, library="4K Movies")
    deliver(sessions, [58, 5, 4, 3], library="4K Movies")
    deliver(sessions, [5, 4, 3], 1, watched_ago=2)

    assert days_to_watch(sessions) == 3


def test_a_library_the_row_no_longer_covers_is_not_where_it_joined(sessions):
    """Renamed or taken off the row, its last delivery held the title and nothing after says it left."""
    deliver(sessions, [60, 59], 1, watched_ago=2, library="Old name")
    deliver(sessions, [58, 6])
    deliver(sessions, [5, 4, 3], 1, watched_ago=2)

    assert days_to_watch(sessions) == 3


def test_it_is_the_middle_title_so_one_that_sat_for_months_does_not_set_it(sessions):
    deliver(sessions, [3], 1, watched_ago=2)
    deliver(sessions, [4], 2, watched_ago=2, slug="gems")
    deliver(sessions, [102], 3, watched_ago=2, slug="slow")

    assert days_to_watch(sessions) == 2


def test_only_titles_first_watched_in_the_window_count(sessions):
    deliver(sessions, [50], 1, watched_ago=40)
    deliver(sessions, [6], 2, watched_ago=2, slug="gems")

    assert days_to_watch(sessions, "30") == 4
    assert days_to_watch(sessions, "all") == 7


def test_a_title_watched_again_from_a_later_stay_still_counts_its_first_watch_only(sessions):
    deliver(sessions, [50], 1, watched_ago=40)
    deliver(sessions, [6], 1, watched_ago=2)

    assert days_to_watch(sessions, "30") is None
    assert days_to_watch(sessions, "all") == 10


def test_nothing_to_say_without_a_watch_from_a_persons_own_row(sessions):
    """A shared row's titles have no day they were put in front of this person."""
    deliver(sessions, [5], 1)
    with sessions() as session:
        session.add(
            SharedRowWatch(
                user_id=1,
                tmdb_id=2,
                media_type="movie",
                collection_slug="popular",
                title="T2",
                watched_at=NOW - timedelta(days=1),
            )
        )
        session.commit()

    assert days_to_watch(sessions) is None
