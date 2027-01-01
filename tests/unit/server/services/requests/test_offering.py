"""What the shared chooser is told about one person."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from shortlist.engine.models import ArrTarget, HoldFilter, MediaType, PoolTitle, RequestConfig, SeerrTarget
from shortlist.server.db.models import MissingPick, RequestCandidate, User, WatchedTitle
from shortlist.server.services.requests import offering
from shortlist.server.services.requests.offering import AppCheck, offers_for, waiting_for
from shortlist.server.settings_store import SettingsStore

OLD, NEW = 1, 2
RADARR = ArrTarget("http://radarr.test", "key", 1, "/movies")
SONARR = ArrTarget("http://sonarr.test", "key", 1, "/tv")
SEERR = SeerrTarget("http://seerr.test", "key")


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


def shows(*tmdb_ids: int) -> list[PoolTitle]:
    return [PoolTitle(tmdb_id=tmdb_id, media_type=MediaType.SHOW, title="A show") for tmdb_id in tmdb_ids]


class FakeTmdb:
    """Every show's TVDB id is its TMDB id plus 1000."""

    def __init__(self) -> None:
        self.looked_up: list[int] = []

    def tvdb_id(self, tmdb_id: int, _media_type) -> int:
        self.looked_up.append(tmdb_id)
        return tmdb_id + 1000


@respx.mock
def test_a_pass_reads_each_download_app_once_and_looks_up_only_the_shows_it_is_asked_about():
    films_read = respx.get(f"{RADARR.url}/api/v3/movie").respond(json=[{"tmdbId": OLD}])
    films_refused = respx.get(f"{RADARR.url}/api/v3/exclusions").respond(json=[{"tmdbId": 5}])
    shows_read = respx.get(f"{SONARR.url}/api/v3/series").respond(json=[{"tvdbId": 1007}])
    shows_refused = respx.get(f"{SONARR.url}/api/v3/importlistexclusion").respond(json=[{"tvdbId": 1008}])
    tmdb = FakeTmdb()
    allow = AppCheck(RequestConfig(radarr=RADARR, sonarr=SONARR), tmdb)

    assert [t.tmdb_id for t in allow([*films(OLD, NEW, 5), *shows(7, 8, 9)])] == [NEW, 9]
    assert [t.tmdb_id for t in allow(films(OLD, 3))] == [3]
    assert [read.call_count for read in (films_read, films_refused, shows_read, shows_refused)] == [1, 1, 1, 1]
    assert tmdb.looked_up == [7, 8, 9]


@respx.mock
def test_a_download_app_that_could_not_be_read_for_one_person_is_read_again_for_the_next():
    respx.get(f"{RADARR.url}/api/v3/exclusions").respond(json=[])
    respx.get(f"{RADARR.url}/api/v3/movie").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json=[{"tmdbId": OLD}])]
    )
    allow = AppCheck(RequestConfig(radarr=RADARR), None)

    assert [t.tmdb_id for t in allow(films(OLD))] == [OLD]
    assert allow(films(OLD)) == []


@respx.mock
def test_overseerr_is_read_again_for_the_next_person_until_five_reads_have_failed():
    library = respx.get(f"{SEERR.url}/api/v1/media").respond(401)
    respx.get(url__regex=r".*/api/v1/bl(oc|ac)klist").respond(404)
    allow = AppCheck(RequestConfig(target="overseerr", overseerr=SEERR), None)

    for _person in range(8):
        assert [t.tmdb_id for t in allow(films(OLD))] == [OLD]

    assert library.call_count == 6


def test_titles_tmdb_cannot_answer_for_are_offered_and_it_is_soon_left_alone(monkeypatch):
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda _cfg, _tmdb, titles, _apps: titles)
    asked = []

    class Down:
        def details(self, tmdb_id, _media_type):
            asked.append(tmdb_id)
            raise RuntimeError("TMDB API error HTTP 503")

    allow = AppCheck(RequestConfig(hold_movies=HoldFilter(genres=frozenset({99}))), Down())

    assert allow(films(*range(1, 20))) == films(*range(1, 20))
    assert asked == [1, 2, 3, 4, 5]


def test_a_title_the_owner_always_wants_to_be_asked_about_is_not_shown_to_anyone(monkeypatch):
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda _cfg, _tmdb, titles, _apps: titles)
    looked_up = []

    def held(_tmdb, title, _holds, _lookups):
        looked_up.append(title.tmdb_id)
        return "tag" if title.tmdb_id == OLD else ""

    monkeypatch.setattr(offering, "hold_reason", held)
    allow = AppCheck(RequestConfig(hold_movies=HoldFilter(genres=frozenset({99}))), None)

    assert [t.tmdb_id for t in allow(films(OLD, NEW))] == [NEW]
    assert [t.tmdb_id for t in allow(films(OLD, NEW))] == [NEW]
    assert looked_up == [OLD, NEW]


def test_the_ai_is_told_of_the_titles_by_when_they_were_really_watched(session, user):
    copied = datetime(2027, 1, 1, tzinfo=UTC)
    long_ago = copied - timedelta(days=400)
    for rating_key, (title, viewed_at, really) in enumerate(
        (
            ("Oldest", copied, long_ago),
            ("Newest", copied, long_ago + timedelta(days=200)),
            ("Never copied", long_ago + timedelta(days=100), None),
            ("Middle", copied, long_ago + timedelta(days=50)),
        ),
        start=1,
    ):
        session.add(
            WatchedTitle(
                user_id=user.id,
                section_key="1",
                rating_key=rating_key,
                media_type="movie",
                title=title,
                viewed_at=viewed_at,
                source_viewed_at=really,
            )
        )
    session.commit()

    assert offering._recently_watched(session, user.id) == ["Newest", "Never copied", "Middle", "Oldest"]
