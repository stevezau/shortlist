"""What the shared chooser is told about one person."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from shortlist.engine.models import HoldFilter, MediaType, PoolTitle, RequestConfig
from shortlist.server.db.models import MissingPick, RequestCandidate, User
from shortlist.server.services.requests import offering
from shortlist.server.services.requests.offering import AppCheck, offers_for, waiting_for
from shortlist.server.settings_store import SettingsStore

OLD, NEW = 1, 2


@pytest.fixture
def user(session) -> User:
    person = User(plex_account_id=1, username="alex", slug="alex")
    session.add(person)
    session.flush()
    for tmdb_id, year, score in ((OLD, 1986, 12.0), (NEW, datetime.now(UTC).year, 10.0)):
        session.add(
            MissingPick(
                user_id=person.id,
                tmdb_id=tmdb_id,
                media="movie",
                title=f"Film {tmdb_id}",
                year=year,
                votes=900,
                score=score,
            )
        )
    session.commit()
    return person


def offered(session, user, **kwargs) -> list[int]:
    return [offer.title.tmdb_id for offer in offers_for(session, user, 2, owned=set(), **kwargs)]


@pytest.mark.parametrize(
    ("server", "own", "order"), [(0.0, None, [OLD, NEW]), (0.5, None, [NEW, OLD]), (0.5, 0.0, [OLD, NEW])]
)
def test_a_caller_without_a_lean_of_its_own_gets_the_servers(session, user, server, own, order):
    SettingsStore(session).set("recommendations.recency", server)

    assert offered(session, user, recency=own) == order


def test_only_titles_from_their_own_pool_that_the_owner_has_not_decided_on_are_waiting(session, user):
    for tmdb_id, status, excluded in ((OLD, "pending", False), (NEW, "sent", False), (3, "pending", False)):
        session.add(
            RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="A film", status=status, excluded=excluded)
        )
    session.commit()

    assert waiting_for(session, user, owned=set()) == {("movie", OLD)}
    assert waiting_for(session, user, owned={("movie", OLD)}) == set()
    assert waiting_for(session, user, owned=set(), media=MediaType.SHOW) == set()


def test_one_the_download_app_was_told_never_to_fetch_is_not_waiting(session, user):
    session.add(RequestCandidate(tmdb_id=OLD, media_type="movie", title="A film", status="pending", excluded=True))
    session.commit()

    assert waiting_for(session, user, owned=set()) == set()


def test_one_of_a_genre_they_exclude_is_not_waiting(session, user):
    session.add(RequestCandidate(tmdb_id=OLD, media_type="movie", title="A film", status="pending"))
    session.query(MissingPick).update({"genres": ["Horror"]})
    user.prefs = {"excluded_genres": ["horror"]}
    session.commit()

    assert waiting_for(session, user, owned=set()) == set()


def films(*tmdb_ids: int) -> list[PoolTitle]:
    return [PoolTitle(tmdb_id=tmdb_id, media_type=MediaType.MOVIE, title="A film") for tmdb_id in tmdb_ids]


def test_the_download_apps_are_asked_about_each_title_once_and_about_everyones_at_the_first(monkeypatch):
    asked = []

    def all_but_the_old_one(_cfg, _tmdb, titles):
        asked.append(sorted(title.tmdb_id for title in titles))
        return [title for title in titles if title.tmdb_id != OLD]

    monkeypatch.setattr(offering, "drop_what_apps_have", all_but_the_old_one)
    old, new, other, late = films(OLD, NEW, 3, 4)
    allow = AppCheck(RequestConfig(), None, "wait", [new, other])

    assert allow([old, new]) == [new]
    assert allow([other, old]) == [other]
    assert asked == [[OLD, NEW, 3]]
    assert allow([late]) == [late]
    assert asked == [[OLD, NEW, 3], [4]]


@pytest.mark.parametrize(("mode", "kept"), [("send_suggested", [NEW]), ("send_all", [NEW]), ("wait", [OLD, NEW])])
def test_a_held_title_is_left_out_only_when_adding_it_would_send_it(monkeypatch, mode, kept):
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda _cfg, _tmdb, titles: titles)
    looked_up = []

    def held(_tmdb, title, _holds):
        looked_up.append(title.tmdb_id)
        return "tag" if title.tmdb_id == OLD else ""

    monkeypatch.setattr(offering, "hold_reason", held)
    allow = AppCheck(RequestConfig(hold_movies=HoldFilter(genres=frozenset({99}))), None, mode)

    assert [t.tmdb_id for t in allow(films(OLD, NEW))] == kept
    assert [t.tmdb_id for t in allow(films(OLD, NEW))] == kept
    assert looked_up == ([] if mode == "wait" else [OLD, NEW])
