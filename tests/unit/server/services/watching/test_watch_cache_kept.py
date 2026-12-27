"""Watches kept from a replaced Plex server: they last until the new server says as much itself (#323)."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.db.models import WatchedTitle, WatchEvent, WatchSyncState
from shortlist.server.services.watching.cache import WatchCache
from shortlist.server.services.watching.on_server import OnServer
from tests.unit.server.services.watching.watch_cache_support import (  # noqa: F401
    SECTION,
    sync,
    user_id,
    watched,
)

WHEN = datetime(2026, 1, 1, tzinfo=UTC)
JUST_NOW = datetime.now(UTC)
NOTHING_ON_SERVER = OnServer(titles=frozenset(), placeholders=frozenset())


def _keep(sessions, user_id, tmdb_id: int = 7, **fields) -> None:
    values = {"section_key": SECTION, "media_type": "movie", "rating_key": -tmdb_id, "title": "Heat"}
    values |= {"viewed_at": WHEN, "source_viewed_at": WHEN}
    with sessions() as session:
        session.add(WatchedTitle(user_id=user_id, tmdb_id=tmdb_id, **(values | fields)))
        session.commit()


def _rows(sessions) -> list[tuple[str, int]]:
    with sessions() as session:
        return sorted((row.section_key, row.rating_key) for row in session.query(WatchedTitle))


def _heat(**changes):
    return replace(watched("Heat", tmdb_id=7, rating_key=500), **changes)


def _sync(sessions, user_id, items, **kwargs) -> None:
    kwargs.setdefault("on_server", NOTHING_ON_SERVER)
    sync(WatchCache(), sessions, user_id, items, **kwargs)


class TestTheServerTakesOver:
    def test_a_kept_watch_goes_once_its_library_or_the_unmatched_ones_report_it(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id)
        _keep(seeded_sessions, user_id, section_key="previous-movie")
        _keep(seeded_sessions, user_id, section_key="9")

        _sync(seeded_sessions, user_id, [_heat()])

        assert _rows(seeded_sessions) == [(SECTION, 500), ("9", -7)]
        with seeded_sessions() as session:
            assert session.query(WatchSyncState.item_count).scalar() == 1

    def test_a_kept_watch_of_the_other_media_type_stays(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id, section_key="previous-show", media_type="show")

        _sync(seeded_sessions, user_id, [_heat()])

        assert ("previous-show", -7) in _rows(seeded_sessions)

    def test_a_kept_rating_stays_until_the_live_record_has_one(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id, user_rating=2.0)

        _sync(seeded_sessions, user_id, [_heat()])
        assert _rows(seeded_sessions) == [(SECTION, -7), (SECTION, 500)]

        _sync(seeded_sessions, user_id, [_heat(user_rating=6.0)])
        assert _rows(seeded_sessions) == [(SECTION, 500)]

    def test_a_kept_show_stays_until_the_server_reports_as_many_episodes(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id, media_type="show", viewed_leaf_count=8)
        show = _heat(media_type=MediaType.SHOW, viewed_leaf_count=3, leaf_count=10)

        _sync(seeded_sessions, user_id, [show], media_type=MediaType.SHOW)
        assert _rows(seeded_sessions) == [(SECTION, -7), (SECTION, 500)]

        _sync(seeded_sessions, user_id, [replace(show, viewed_leaf_count=8)], media_type=MediaType.SHOW)
        assert _rows(seeded_sessions) == [(SECTION, 500)]

    @pytest.mark.parametrize(
        ("kept", "live"),
        [
            ({"watch_count": 6}, {}),
            ({"viewed_at": JUST_NOW, "source_viewed_at": JUST_NOW}, {}),
            ({"user_rating": 2.0}, {"user_rating": 6.7}),
        ],
        ids=["more plays", "a newer date", "a rating a person typed"],
    )
    def test_a_kept_watch_that_says_more_stays(self, seeded_sessions, user_id, kept, live):
        _keep(seeded_sessions, user_id, **kept)

        _sync(seeded_sessions, user_id, [_heat(**live)])

        assert _rows(seeded_sessions) == [(SECTION, -7), (SECTION, 500)]

    def test_a_watch_copied_by_an_older_version_is_left_as_it_is(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id, rating_key=42)

        _sync(seeded_sessions, user_id, [_heat()])

        assert _rows(seeded_sessions) == [(SECTION, 42), (SECTION, 500)]

    def test_a_trailer_play_never_takes_a_kept_watch_away(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id)

        _sync(
            seeded_sessions,
            user_id,
            [_heat()],
            on_server=OnServer(titles=frozenset(), placeholders=frozenset({500})),
        )
        _sync(seeded_sessions, user_id, [_heat()], on_server=None)  # trailers unknown

        assert (SECTION, -7) in _rows(seeded_sessions)


class TestCopiedHistory:
    """The account was given somebody's history with "copy watch history", which Plex dates the day of the copy."""

    def _copied(self, sessions, rating_key: int, **fields) -> None:
        with sessions() as session:
            session.add(
                WatchEvent(
                    plex_account_id=1,
                    rating_key=rating_key,
                    media_type="movie",
                    viewed_at=WHEN,
                    source="transfer",
                    **fields,
                )
            )
            session.commit()

    def test_a_kept_watch_outlives_a_copy_made_on_this_server(self, seeded_sessions, user_id):
        """Undoing the copy deletes the copied record, which must not have replaced the person's own."""
        _keep(seeded_sessions, user_id)
        self._copied(seeded_sessions, 500)

        _sync(seeded_sessions, user_id, [_heat()])

        assert _rows(seeded_sessions) == [(SECTION, -7), (SECTION, 500)]

    def test_a_record_dated_by_a_copy_on_the_old_server_takes_the_kept_date(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id)
        self._copied(seeded_sessions, -500, created_at=datetime.now(UTC) - timedelta(days=1))

        _sync(seeded_sessions, user_id, [_heat()])  # watched, says Plex, a day ago

        assert _rows(seeded_sessions) == [(SECTION, 500)]
        with seeded_sessions() as session:
            assert session.query(WatchedTitle.source_viewed_at).scalar() == WHEN

    def test_a_watch_after_the_last_copy_keeps_its_own_date(self, seeded_sessions, user_id):
        _keep(seeded_sessions, user_id)
        self._copied(seeded_sessions, -500, created_at=datetime.now(UTC) - timedelta(days=9))

        _sync(seeded_sessions, user_id, [_heat()])

        assert _rows(seeded_sessions) == [(SECTION, 500)]
        with seeded_sessions() as session:
            assert session.query(WatchedTitle.source_viewed_at).scalar() is None
