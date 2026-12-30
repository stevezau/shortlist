"""The library page's routes."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.library.meaning import text_key, title_text
from shortlist.engine.library.similar import SimilarTitles
from shortlist.engine.library.table import TitleRow, TitleScores
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Job
from shortlist.server.services.agents.lists import NO_PROVIDER
from shortlist.server.services.library import ai_read, find
from tests.unit.engine.library.meaning_support import vector


def test_status_counts_the_titles_held(client: TestClient, monkeypatch):
    service = client.app.state.run_service
    monkeypatch.setattr(service.embedder, "why_not", lambda: None)
    service.library_table.replace_section(
        "1", "sig", [TitleRow(section_key="1", rating_key=1, tmdb_id=1, media=MediaType.MOVIE, title="Harbour")]
    )

    response = client.get("/api/library/status")

    assert response.json() == {
        "enabled": True,
        "titles": 1,
        "films": 1,
        "ready": 0,
        "problem": None,
        "reading": False,
        "live": False,
        "checked_at": None,
        "updated_at": None,
    }


def test_status_says_why_titles_cannot_be_read(client: TestClient, monkeypatch):
    monkeypatch.setattr(client.app.state.run_service.embedder, "why_not", lambda: "The model files are missing.")

    assert client.get("/api/library/status").json()["problem"] == "The model files are missing."


def test_a_read_in_progress_replaces_what_went_wrong_with_the_last_one(client: TestClient, monkeypatch):
    monkeypatch.setattr(client.app.state.run_service.embedder, "why_not", lambda: None)
    before = datetime(2026, 5, 1, 4, tzinfo=UTC)
    with client.app.state.sessions() as session:
        session.add(
            Job(kind="library.index", status="done", finished_at=before, payload={}, result={"problem": "It broke."})
        )
        session.commit()
    assert client.get("/api/library/status").json()["problem"] == "It broke."

    with client.app.state.sessions() as session:
        session.add(Job(kind="library.index", status="running", payload={}))
        session.commit()
    status = client.get("/api/library/status").json()

    assert (status["reading"], status["problem"]) == (True, None)


def test_status_is_for_the_owner_only(client: TestClient):
    client.cookies.clear()

    assert client.get("/api/library/status").status_code == 401


def _title(key: int, title: str, summary: str = "", media: MediaType = MediaType.MOVIE) -> TitleRow:
    return TitleRow(section_key="1", rating_key=key, tmdb_id=key, media=media, title=title, summary=summary)


def _hold(client: TestClient, *rows: TitleRow) -> None:
    client.app.state.run_service.library_table.replace_section("1", "sig", rows)


def test_status_says_when_each_kind_of_read_last_finished(client: TestClient):
    checked, updated = datetime(2026, 5, 1, 4, tzinfo=UTC), datetime(2026, 5, 1, 9, tzinfo=UTC)
    with client.app.state.sessions() as session:
        for kind, status, at in (
            ("library.index", "done", checked),
            ("library.index", "failed", checked + timedelta(hours=6)),
            ("library.update", "done", updated),
        ):
            session.add(Job(kind=kind, status=status, finished_at=at, payload={}))
        session.commit()

    status = client.get("/api/library/status").json()

    assert (status["checked_at"], status["updated_at"]) == (checked.isoformat(), updated.isoformat())


def test_a_name_leads_and_the_rest_are_found_by_its_words_until_titles_are_compared(client: TestClient):
    _hold(
        client, _title(1, "The Lighthouse Keeper"), _title(2, "Harbour", "An old lighthouse burns."), _title(3, "Rain")
    )

    found = client.get("/api/library/search", params={"words": "lighthouse"}).json()

    assert [t["title"] for t in found["named"]] == ["The Lighthouse Keeper"]
    assert [t["title"] for t in found["found"]] == ["Harbour"], "a named title is not listed twice"
    assert found["how"] == "words"


def test_the_title_itself_comes_before_longer_names_that_hold_it(client: TestClient):
    _hold(client, _title(1, "In the Heat of the Night"), _title(2, "Heat Wave"), _title(3, "Heat"))

    found = client.get("/api/library/search", params={"words": "heat"}).json()

    assert [t["title"] for t in found["named"]] == ["Heat", "Heat Wave", "In the Heat of the Night"]


@pytest.mark.parametrize(
    ("words", "close"),
    [("heatt", ["Heat"]), ("the lighthose keeper", ["The Lighthouse Keeper"]), ("a quiet week in spring", [])],
)
def test_a_misspelled_title_is_still_found(client: TestClient, words, close):
    _hold(client, _title(1, "Heat"), _title(2, "The Lighthouse Keeper"), _title(3, "Rain"))

    found = client.get("/api/library/search", params={"words": words}).json()

    assert (found["named"], [t["title"] for t in found["close"]]) == ([], close)


def test_close_spellings_are_offered_only_when_no_name_has_the_words(client: TestClient):
    _hold(client, _title(1, "Heat"), _title(2, "Heart"), _title(3, "Heart", media=MediaType.SHOW))

    assert client.get("/api/library/search", params={"words": "heat"}).json()["close"] == []
    shows = client.get("/api/library/search", params={"words": "heat", "media": "show"}).json()
    assert [(t["title"], t["media"]) for t in shows["close"]] == [("Heart", "show")]


def test_a_description_is_answered_by_what_titles_are_about(client: TestClient, monkeypatch):
    harbour = _title(2, "Harbour")
    _hold(client, harbour)
    asked = {}

    def matching(words, **filters):
        asked.update(filters, words=words)
        return [harbour]

    similar = SimpleNamespace(matching=matching)
    monkeypatch.setattr(type(client.app.state.run_service), "similar_titles", lambda self: similar)

    found = client.get("/api/library/search", params={"words": "a man alone  by the sea", "media": "movie"}).json()

    assert ([t["title"] for t in found["found"]], found["how"]) == (["Harbour"], "description")
    assert (asked["words"], asked["media"]) == ("a man alone by the sea", MediaType.MOVIE)


def test_only_films_or_only_shows(client: TestClient):
    _hold(client, _title(1, "Harbour"), _title(2, "Harbour", media=MediaType.SHOW))

    found = client.get("/api/library/search", params={"words": "Harbour", "media": "show"}).json()

    assert [(t["tmdb_id"], t["media"]) for t in found["named"]] == [(2, "show")]


def test_alike_titles_of_one_the_library_holds(client: TestClient, monkeypatch):
    rain = _title(3, "Rain")
    _hold(client, _title(1, "Harbour"), rain)
    similar = SimpleNamespace(nearest=lambda to, **filters: [rain] if to.title == "Harbour" else None)
    monkeypatch.setattr(type(client.app.state.run_service), "similar_titles", lambda self: similar)

    found = client.get("/api/library/alike/movie/1").json()

    assert ([t["title"] for t in found["found"]], found["how"]) == (["Rain"], "alike")
    gone = client.get("/api/library/alike/movie/99")
    assert (gone.status_code, gone.json()["detail"]) == (409, "This title is not in your libraries any more.")


def test_a_title_typed_by_its_name_answers_with_the_ones_like_it(client: TestClient, monkeypatch):
    rain = _title(3, "Rain")
    _hold(client, _title(1, "Harbour"), rain)
    similar = SimpleNamespace(nearest=lambda to, **_: [rain], matching=lambda words, **_: [])
    monkeypatch.setattr(type(client.app.state.run_service), "similar_titles", lambda self: similar)

    found = client.get("/api/library/search", params={"words": "harbour"}).json()

    assert ([t["title"] for t in found["alike"]], found["alike_to"]) == (["Rain"], {"title": "Harbour", "year": None})
    other = client.get("/api/library/search", params={"words": "by the sea"}).json()
    assert (other["alike"], other["alike_to"]) == ([], None)


def test_a_blank_search_is_refused(client: TestClient):
    assert client.get("/api/library/search", params={"words": "   "}).status_code == 422


def _score(client: TestClient, **imdb: float) -> None:
    table = client.app.state.run_service.library_table
    table.save_ratings([(int(key[1:]), int(key[1:]), TitleScores(imdb=value)) for key, value in imdb.items()])


def test_filters_apply_before_the_cut_by_description(client: TestClient, monkeypatch):
    poor, good = _title(1, "Harbour"), _title(2, "Jetty")
    _hold(client, poor, good)
    _score(client, k1=4.0, k2=8.0)

    def matching(words, *, media, limit, keep):
        return [row for row in (poor, good) if keep(row)][:1]

    monkeypatch.setattr(
        type(client.app.state.run_service), "similar_titles", lambda self: SimpleNamespace(matching=matching)
    )

    found = client.get("/api/library/search", params={"words": "by the sea", "min_rating": 7}).json()

    assert [t["title"] for t in found["found"]] == ["Jetty"]


def test_filters_without_words(client: TestClient):
    _hold(client, _title(1, "Harbour"), _title(2, "Jetty"), _title(3, "Rain"))
    _score(client, k1=7.0, k2=8.0)

    found = client.get("/api/library/search", params={"min_rating": 6}).json()

    assert (found["how"], found["named"], found["close"]) == ("filters", [], [])
    assert [(t["title"], t["imdb"], t["rt_critic"]) for t in found["found"]] == [
        ("Jetty", 8.0, None),
        ("Harbour", 7.0, None),
    ]


@pytest.mark.parametrize(("words", "how"), [("", "filters"), ("the sea", "words")])
def test_a_length_keeps_only_titles_known_to_be_that_short(client: TestClient, words, how):
    _hold(
        client,
        replace(_title(1, "Harbour"), minutes=90, summary="Lost at sea."),
        replace(_title(2, "Jetty"), minutes=91, summary="Found at sea."),
        replace(_title(3, "Rain"), minutes=None, summary="Out at sea."),
    )

    found = client.get("/api/library/search", params={"words": words, "max_minutes": 90}).json()

    assert (found["how"], [(t["title"], t["minutes"]) for t in found["found"]]) == (how, [("Harbour", 90)])


def test_filters_alone_say_how_many_titles_fit_beyond_the_ones_listed(client: TestClient, monkeypatch):
    monkeypatch.setattr(find, "FILTERED_LIMIT", 1)
    _hold(client, _title(1, "Harbour"), _title(2, "Jetty"), _title(3, "Rain"))
    _score(client, k1=7.0, k2=8.0)

    found = client.get("/api/library/search", params={"min_rating": 6}).json()

    assert ([t["title"] for t in found["found"]], found["total"]) == (["Jetty"], 2)
    assert client.get("/api/library/search", params={"words": "rain"}).json()["total"] is None


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"sort": "imdb", "media": "movie"},
        {"min_rating": 0},
        {"year_from": 2000, "year_to": 1990},
        {"max_minutes": 0},
    ],
)
def test_no_words_and_no_filter_is_422(client: TestClient, params):
    assert client.get("/api/library/search", params=params).status_code == 422


def test_filter_options(client: TestClient):
    _hold(
        client,
        TitleRow(
            "1", 1, 1, MediaType.MOVIE, "Harbour", year=1999, genres="Drama", content_rating="PG", countries="France"
        ),
        TitleRow("1", 2, 2, MediaType.SHOW, "Jetty", year=2010, genres="Comedy"),
    )
    _score(client, k1=7.0)

    options = client.get("/api/library/filters", params={"media": "movie"}).json()

    assert options == {
        "genres": ["Drama"],
        "age_ratings": ["PG"],
        "countries": ["France"],
        "year_min": 1999,
        "year_max": 1999,
        "rated": 1,
    }
    client.cookies.clear()
    assert client.get("/api/library/filters").status_code == 401


def test_a_title_ruled_out_is_not_found_and_the_answer_says_what_was_read(client: TestClient):
    _hold(client, _title(1, "The Matrix"), _title(2, "Harbour"), _title(3, "Rain"))

    found = client.get("/api/library/search", params={"words": "not the matrix"}).json()

    assert (found["named"], found["close"]) == ([], [])
    assert {t["title"] for t in found["found"]} == {"Harbour", "Rain"}
    assert (found["how"], found["total"]) == ("filters", 2)
    assert found["understood"] == {"words": "", "parts": [{"kind": "without", "name": "The Matrix", "rest": ""}]}


def test_like_a_title_searches_by_likeness_and_leaves_out_what_was_ruled_out(client: TestClient, monkeypatch):
    _hold(client, *(_title(n, name) for n, name in enumerate(("The Matrix", "Inception", "Harbour", "Rain"), 1)))
    service = client.app.state.run_service
    seen = {}

    def nearest(to, *, media, limit, among, keep):
        seen.update(to=[row.title for row in to], among=among, media=media)
        return [row for row in service.library_table.titles() if keep(row)]

    monkeypatch.setattr(service, "similar_titles", lambda: SimpleNamespace(nearest=nearest))

    found = client.get("/api/library/search", params={"words": "films like the matrix but not inception"}).json()

    assert seen == {"to": ["The Matrix"], "among": None, "media": MediaType.MOVIE}
    assert ({t["title"] for t in found["found"]}, found["how"]) == ({"Harbour", "Rain"}, "alike")


def test_other_words_beside_a_likeness_narrow_what_it_ranks(client: TestClient, monkeypatch):
    _hold(client, *(_title(n, name) for n, name in enumerate(("The Matrix", "Harbour", "Rain"), 1)))
    held = client.app.state.run_service.library_table
    similar = SimpleNamespace(
        matching=lambda words, **_: [row for row in held.titles() if words == "by the sea" and row.title == "Harbour"],
        nearest=lambda to, among, **_: [row for row in held.titles() if row.rating_key in among],
    )
    monkeypatch.setattr(client.app.state.run_service, "similar_titles", lambda: similar)

    found = client.get("/api/library/search", params={"words": "by the sea, like the matrix"}).json()

    assert [t["title"] for t in found["found"]] == ["Harbour"]


def test_like_a_title_goes_by_shared_words_while_titles_cannot_be_compared(client: TestClient):
    _hold(
        client,
        _title(1, "The Matrix", "A hacker wakes from a simulation."),
        _title(2, "Harbour", "A simulation of a storm."),
        _title(3, "Inception", "A thief inside a simulation."),
        _title(4, "Rain", "Two farmers wait."),
    )

    found = client.get("/api/library/search", params={"words": "films like the matrix but not inception"}).json()

    assert ([t["title"] for t in found["found"]], found["how"]) == (["Harbour"], "alike")
    assert [part["name"] for part in found["understood"]["parts"]] == ["The Matrix", "Inception", "Films"]


def test_a_title_held_twice_is_counted_once_when_something_else_is_left_out(client: TestClient):
    table = client.app.state.run_service.library_table
    table.replace_section("1", "sig", [_title(1, "The Matrix"), _title(2, "Harbour")])
    table.replace_section("2", "sig", [replace(_title(2, "Harbour"), section_key="2", rating_key=22)])

    found = client.get("/api/library/search", params={"words": "not the matrix"}).json()

    assert (len(found["found"]), found["total"]) == (1, 1)


@pytest.mark.parametrize(
    ("words", "names"),
    [
        ("like the matrix", ["Harbour", "Rain", "Orchard"]),
        ("like the matrix, without rain", ["Harbour", "Orchard"]),
        # No model here to read "farmers", so the word itself is looked for.
        ("farmers, like the matrix", ["Rain", "Orchard"]),
    ],
)
def test_likeness_from_the_titles_own_vectors(client: TestClient, monkeypatch, words, names):
    rows = {
        _title(1, "The Matrix", "A hacker."): vector(1, 0, 0),
        _title(2, "Harbour", "A storm."): vector(0.9, 0.1, 0),
        _title(3, "Rain", "Two farmers wait."): vector(0.5, 0.5, 0),
        _title(4, "Orchard", "The farmers plant."): vector(0, 0, 1),
    }
    _hold(client, *rows)
    service = client.app.state.run_service
    service.library_table.save_vectors([(text_key(title_text(row)), v) for row, v in rows.items()])
    monkeypatch.setattr(service, "similar_titles", lambda: SimilarTitles(service.library_table, None))

    found = client.get("/api/library/search", params={"words": words}).json()

    assert [t["title"] for t in found["found"]] == names


def test_the_ai_reads_a_search_only_once_it_is_turned_on(client: TestClient, monkeypatch):
    _hold(client, _title(1, "Harbour"), _title(2, "Jetty"))
    asked = []

    def complete(system, user, *, max_tokens=None):
        asked.append(user)
        return '{"media": "movie", "titles": ["Jetty"]}'

    monkeypatch.setattr(
        ai_read, "owner_curator", lambda _state: SimpleNamespace(name="reader", model="", complete=complete)
    )
    body = {"words": "  something  by the sea"}

    off = client.post("/api/library/search/read", json=body)
    assert (off.status_code, asked) == (409, [])

    assert client.put("/api/settings", json={"values": {"library.ai_search": True}}).status_code == 200
    assert client.post("/api/library/search/read", json={"words": "  "}).status_code == 422
    answer = client.post("/api/library/search/read", json=body).json()

    assert asked == ["something by the sea"]
    assert answer["found"][0]["title"] == "Jetty"
    assert answer["read"] == [{"key": "media", "name": "Films"}]


def test_only_the_owners_browser_may_have_the_ai_read_a_search(client: TestClient, monkeypatch):
    client.put("/api/settings", json={"values": {"library.ai_search": True}})
    asked = []
    monkeypatch.setattr(ai_read, "search", lambda *args: asked.append(args))
    monkeypatch.setattr(client.app.state, "verify_api_token", lambda _token: True)
    bearer = {"Authorization": "Bearer anything"}

    assert client.get("/api/library/filters", headers=bearer).status_code == 200
    refused = client.post("/api/library/search/read", json={"words": "by the sea"}, headers=bearer)

    assert (refused.status_code, asked) == (403, [])


def test_a_search_with_no_ai_connected_says_so(client: TestClient):
    client.put("/api/settings", json={"values": {"library.ai_search": True}})

    answer = client.post("/api/library/search/read", json={"words": "by the sea"})

    assert (answer.status_code, answer.json()["detail"]) == (409, NO_PROVIDER)
