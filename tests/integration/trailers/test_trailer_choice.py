"""Which titles a Titles to ask for row holds: its lean on release date, and the titles waiting on the Requests page."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.db.models import MissingPick, PickOffer, RequestCandidate, TrailerPick, User
from shortlist.server.services.trailers import choose
from shortlist.server.services.trailers.state import Outcome
from tests.integration.trailers.prepare_support import FILMS, TV, trailer_rows

NEW_YEAR = datetime.now(UTC).year
OLD, MIDDLE, NEW = 11, 12, 13


@pytest.fixture
def people(app) -> list[int]:
    """Everyone's id. Each wants an old, a middling and a new film, the older the better its score."""
    app.set("recommendations.recency", 0.0)
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        everyone = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        for user_id in everyone:
            want(session, user_id, OLD, year=1986, score=12.0)
            want(session, user_id, MIDDLE, year=NEW_YEAR - 8, score=11.0)
            want(session, user_id, NEW, year=NEW_YEAR, score=10.0)
        session.commit()
    size(app, 1)
    return everyone


def want(session, user_id: int, tmdb_id: int, *, year: int, score: float) -> None:
    session.add(
        MissingPick(
            user_id=user_id, tmdb_id=tmdb_id, media="movie", title=f"Film {tmdb_id}", year=year, votes=900, score=score
        )
    )


def size(app, titles: int, **changes) -> None:
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        for field, value in {"size": titles, **changes}.items():
            setattr(row, field, value)
        session.commit()


def waits(app, tmdb_id: int, status: str = "pending") -> None:
    with app.state.sessions() as session:
        session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title=f"Film {tmdb_id}", status=status))
        session.commit()


def offered(app, user_id: int, tmdb_id: int, *, days_ago: int) -> None:
    at = datetime.now(UTC) - timedelta(days=days_ago)
    with app.state.sessions() as session:
        session.add(PickOffer(user_id=user_id, tmdb_id=tmdb_id, media="movie", channel="trailer", offered_at=at))
        session.commit()


def choose_titles(app, *, safe_mode: bool = False) -> set[int]:
    """One pass. Returns the titles somebody holds after it."""
    libraries = {MediaType.MOVIE: str(FILMS), MediaType.SHOW: str(TV)}
    held = choose.choose(app.state, app.context(), libraries, set(), Outcome(dry_run=safe_mode))
    return {tmdb_id for _media, tmdb_id in held}


def held_by(app, user_id: int) -> list[int]:
    with app.state.sessions() as session:
        picks = session.query(TrailerPick.tmdb_id).filter_by(user_id=user_id).order_by(TrailerPick.id)
        return [tmdb_id for (tmdb_id,) in picks]


@pytest.mark.parametrize(
    ("server", "own", "first"),
    [(0.0, None, OLD), (1.0, None, NEW), (1.0, 0.0, OLD), (0.0, 1.0, NEW), (1.0, -1.0, OLD)],
    ids=["age ignored", "server's lean", "row ignores age", "row leans newer", "row leans older"],
)
def test_the_rows_lean_on_release_date_or_else_the_servers_decides_who_gets_what(app, people, server, own, first):
    app.set("recommendations.recency", server)
    size(app, 1, recency=own)

    choose_titles(app)

    assert [held_by(app, user_id) for user_id in people] == [[first]] * len(people)


@pytest.mark.parametrize("where", ["server", "row"])
def test_a_changed_lean_chooses_again_and_keeps_what_is_still_among_the_best(app, people, where):
    size(app, 2)
    choose_titles(app)
    assert held_by(app, people[0]) == [OLD, MIDDLE]
    for tmdb_id in (OLD, MIDDLE):
        offered(app, people[0], tmdb_id, days_ago=3)

    if where == "server":
        app.set("recommendations.recency", 1.0)
    else:
        size(app, 2, recency=1.0)
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE, NEW]


def test_a_title_they_hold_stays_when_there_are_too_few_better_ones(app, people):
    size(app, 3)
    choose_titles(app)
    with app.state.sessions() as session:
        session.query(MissingPick).filter(MissingPick.tmdb_id != NEW).delete()
        session.commit()

    app.set("recommendations.recency", 1.0)
    choose_titles(app)

    assert set(held_by(app, people[0])) == {OLD, MIDDLE, NEW}


def test_while_the_lean_stays_the_same_a_better_title_waits_for_a_free_place(app, people):
    choose_titles(app)
    with app.state.sessions() as session:
        want(session, people[0], 14, year=1986, score=99.0)
        session.commit()

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


def test_a_changed_lean_waits_while_no_library_can_take_clips(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)

    choose.choose(app.state, app.context(), {}, set(), Outcome(dry_run=False))
    assert held_by(app, people[0]) == [OLD]
    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


def test_safe_mode_says_what_a_changed_lean_would_choose_and_changes_nothing(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)

    assert choose_titles(app, safe_mode=True) == {NEW}
    assert held_by(app, people[0]) == [OLD]
    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


def test_a_title_waiting_on_the_requests_page_goes_first_for_the_people_whose_rows_wanted_it(app, people):
    waits(app, 21)
    with app.state.sessions() as session:
        want(session, people[0], 21, year=1950, score=0.1)
        session.commit()

    choose_titles(app)

    assert held_by(app, people[0]) == [21]
    assert held_by(app, people[1]) == [OLD]


def test_a_waiting_title_takes_the_place_of_the_one_held_longest(app, people):
    size(app, 2)
    choose_titles(app)

    waits(app, NEW)
    choose_titles(app)
    assert held_by(app, people[0]) == [MIDDLE, NEW]
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE, NEW]


def test_a_row_full_of_waiting_titles_keeps_them(app, people):
    waits(app, OLD)
    choose_titles(app)

    waits(app, NEW)
    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


@pytest.mark.parametrize("status", ["sent", "rejected"])
def test_a_title_the_owner_decided_on_takes_no_place(app, people, status):
    choose_titles(app)
    waits(app, NEW, status)

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


def test_a_waiting_title_they_were_offered_lately_does_not_come_back(app, people):
    choose_titles(app)
    waits(app, NEW)
    offered(app, people[0], NEW, days_ago=20)

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]
    assert held_by(app, people[1]) == [NEW]
