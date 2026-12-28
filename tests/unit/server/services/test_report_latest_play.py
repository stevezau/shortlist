"""The recent feed goes by each person's latest play, and a Most watched tile names the rows it came from."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import (
    Collection,
    PickRow,
    Run,
    RunUser,
    SharedRowWatch,
    User,
    WatchEvent,
    WatchSession,
)
from shortlist.server.services.report_service import effectiveness

NOW = datetime.now(UTC)


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


@pytest.fixture
def sessions(sessions: sessionmaker):
    with sessions() as session:
        for uid, name in ((1, "alex"), (2, "sam")):
            session.add(User(id=uid, plex_account_id=uid + 100, username=name, slug=name, enabled=True))
        session.add(Collection(slug="picked", name="Picked for You", enabled=True))
        session.add(Collection(slug="because", name="Because", name_template="Because you watched {top_seed}"))
        session.add(Collection(slug="popular", name="Popular on SFLIX", enabled=True, build="shared"))
        session.commit()
    yield sessions


def pick(sessions, tmdb_id: int, *, watched: datetime | None, user_id=1, slug="picked", row_title: str = "") -> None:
    """One delivered pick of a series whose Plex key is its TMDB id. `row_title` records what the run called the row."""
    with sessions() as session:
        run_id = None
        if row_title:
            run = Run(trigger="schedule", status="ok", started_at=ago(days=90))
            session.add(run)
            session.flush()
            run_id = run.id
            entry = {"row_slug": slug, "library_key": "2", "row_title": row_title}
            session.add(RunUser(run_id=run_id, user_id=user_id, status="ok", breakdown=[entry]))
        session.add(
            PickRow(
                run_id=run_id,
                user_id=user_id,
                tmdb_id=tmdb_id,
                media_type="show",
                rating_key=tmdb_id,
                rank=1,
                collection_slug=slug,
                section_key="2",
                library="TV Shows",
                title=f"T{tmdb_id}",
                created_at=ago(days=90),
                watched_at=watched,
            )
        )
        session.commit()


def play(sessions, tmdb_id: int, at: datetime, *, account=101, source="history") -> None:
    """An episode of the series in the play log."""
    with sessions() as session:
        session.add(
            WatchEvent(
                plex_account_id=account,
                rating_key=90_000 + tmdb_id,
                show_rating_key=tmdb_id,
                media_type="episode",
                viewed_at=at,
                source=source,
                history_key=f"{account}-{tmdb_id}-{at.timestamp()}",
            )
        )
        session.commit()


def recent(sessions, window: str = "30") -> list[tuple[int, str]]:
    with sessions() as session:
        return [(line["tmdb_id"], line["watched_at"]) for line in effectiveness(session, window)["recent"]]


def iso(at: datetime) -> str:
    return at.isoformat()


class TestTheFeedGoesByTheLatestPlay:
    def test_a_show_credited_long_ago_and_played_last_night_comes_first(self, sessions):
        pick(sessions, 1, watched=ago(days=60))
        pick(sessions, 2, watched=ago(days=2))
        play(sessions, 1, ago(hours=10))

        assert recent(sessions) == [(1, iso(ago(hours=10))), (2, iso(ago(days=2)))]

    def test_a_live_session_counts_as_a_play(self, sessions):
        pick(sessions, 1, watched=ago(days=60))
        with sessions() as session:
            session.add(
                WatchSession(
                    plex_account_id=101,
                    session_key="1",
                    rating_key=90_001,
                    show_rating_key=1,
                    media_type="episode",
                    started_at=ago(hours=3),
                    last_seen_at=ago(hours=2),
                )
            )
            session.commit()

        assert recent(sessions) == [(1, iso(ago(hours=3)))]

    def test_a_transferred_watch_does_not_count(self, sessions):
        pick(sessions, 1, watched=ago(days=60))
        play(sessions, 1, ago(hours=10), source="transfer")

        assert recent(sessions) == []

    def test_only_a_credited_person_is_listed(self, sessions):
        pick(sessions, 1, watched=ago(days=2))
        pick(sessions, 1, watched=None, user_id=2)
        play(sessions, 1, ago(hours=1), account=102)

        assert recent(sessions) == [(1, iso(ago(days=2)))]

    def test_an_old_credit_that_was_not_played_again_stays_out_of_the_window(self, sessions):
        pick(sessions, 1, watched=ago(days=60))

        assert recent(sessions) == []
        assert recent(sessions, "all") == [(1, iso(ago(days=60)))]

    def test_a_replay_lifts_a_title_credited_long_before_twenty_others(self, sessions):
        for tmdb_id in range(1, 22):
            pick(sessions, tmdb_id, watched=ago(days=tmdb_id))
        pick(sessions, 99, watched=ago(days=80))
        play(sessions, 99, ago(days=1, hours=1))

        shown = recent(sessions)

        assert len(shown) == 20
        assert shown[1] == (99, iso(ago(days=1, hours=1)))

    def test_the_counts_stay_on_the_first_credit(self, sessions):
        pick(sessions, 1, watched=ago(days=60))
        play(sessions, 1, ago(hours=10))

        with sessions() as session:
            report = effectiveness(session, "30")

        assert report["overall"]["watched"] == 0
        assert report["top_titles"] == []
        assert sum(bar["watched"] for bar in report["trend"]) == 0


class TestMostWatchedNamesItsRows:
    def rows(self, sessions) -> list[str]:
        with sessions() as session:
            return effectiveness(session, "30")["top_titles"][0]["rows"]

    def test_the_name_the_row_had_on_plex(self, sessions):
        pick(sessions, 1, watched=ago(days=2), row_title="Shows Like Dune")

        assert self.rows(sessions) == ["Shows Like Dune"]

    def test_every_row_it_was_watched_from(self, sessions):
        pick(sessions, 1, watched=ago(days=2))
        with sessions() as session:
            session.add(
                SharedRowWatch(
                    user_id=2,
                    collection_slug="popular",
                    tmdb_id=1,
                    media_type="show",
                    title="T1",
                    watched_at=ago(days=1),
                )
            )
            session.commit()

        assert self.rows(sessions) == ["✨ TV Shows Picked for You", "Popular on SFLIX"]

    def test_one_row_worded_differently_per_person_is_still_one_row(self, sessions):
        pick(sessions, 1, watched=ago(days=2), slug="because", row_title="Because you watched Dune")
        pick(sessions, 1, watched=ago(days=2), slug="because", user_id=2, row_title="Because you watched Arrival")

        assert self.rows(sessions) == ["Because you watched\u2026"]
