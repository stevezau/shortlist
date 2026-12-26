"""The request pass's card language: what it rewrites, what it leaves alone, and that nothing sent changes."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.clients.tmdb import CardText
from shortlist.engine.models import MediaType, MissingTitle, SeerrTarget
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.requests.missing import RowRequest, _enrich, request_missing
from tests.log_support import captured_messages
from tests.unit.engine.requests.requests_support import RADARR, SONARR, FakeTmdb, _cfg, _request_missing, demand_of

GERMAN = CardText("Der Titel", "Die Handlung", "/de.jpg")


def _title(tmdb_id: int, media: MediaType = MediaType.MOVIE) -> MissingTitle:
    return MissingTitle(
        tmdb_id=tmdb_id,
        title=f"t{tmdb_id}",
        media_type=media,
        year=2020,
        rating=8.0,
        vote_count=500,
        overview="English synopsis",
        poster_path="/en.jpg",
    )


def test_the_default_language_asks_for_no_card_text():
    tmdb, title = FakeTmdb(card_texts={1: GERMAN}), _title(1)

    _enrich(tmdb, [title], "en-US", LookupGuard())

    assert tmdb.card_text_calls == []
    assert title.title == "t1"


def test_another_language_overlays_and_a_blank_field_keeps_what_the_title_has():
    tmdb = FakeTmdb(card_texts={1: GERMAN, 2: CardText("Zwei", "", "")})
    first, second = _title(1), _title(2)

    _enrich(tmdb, [first, second], "de-DE", LookupGuard())

    assert (first.title, first.overview, first.poster_path) == ("Der Titel", "Die Handlung", "/de.jpg")
    assert (second.title, second.overview, second.poster_path) == ("Zwei", "English synopsis", "/en.jpg")
    assert not first.text_unread


def test_a_failed_read_keeps_english_and_marks_the_title_unread():
    tmdb, title = FakeTmdb(card_text_raises=True), _title(1)

    with captured_messages("WARNING") as logs:
        _enrich(tmdb, [title], "de-DE", LookupGuard())

    assert (title.title, title.overview, title.text_unread) == ("t1", "English synopsis", True)
    assert len([line for line in logs if "left in English" in line]) == 1


def test_the_whole_run_stops_asking_after_repeated_failures():
    tmdb = FakeTmdb(card_text_raises=True)
    cfg = _cfg(display_language="de-DE", auto_send=False)
    rows = [RowRequest(slug, cfg, demand_of(*(_title(i) for i in range(1, TRIP_AFTER + 4)))) for slug in ("one", "two")]

    report = request_missing(cfg, tmdb, rows, dry_run=True, min_write_interval=0)

    assert len(tmdb.card_text_calls) == TRIP_AFTER, "the second row must not wait the outage out again"
    assert report.queued and all(m.text_unread for m in report.queued)


class _GermanTmdb(FakeTmdb):
    def card_text(self, tmdb_id: int, media_type: MediaType, language: str) -> CardText:
        return GERMAN


def _posted(since: int) -> list[tuple[str, dict]]:
    calls = list(respx.calls)[since:]
    return [(c.request.url.path, json.loads(c.request.content)) for c in calls if c.request.method == "POST"]


def _send_both(language: str, **route) -> list[tuple[str, dict]]:
    before = len(respx.calls)
    titles = demand_of(_title(1), _title(2, MediaType.SHOW))
    report = _request_missing(
        _cfg(display_language=language, **route),
        _GermanTmdb(tvdb={2: 222}),
        titles,
        dry_run=False,
        min_write_interval=0,
    )
    expected = "Der Titel" if language == "de-DE" else "t1"
    assert next(m for m in report.sent if m.tmdb_id == 1).title == expected
    return sorted(_posted(before), key=lambda posted: posted[0])


@pytest.mark.parametrize("route", ["arr", "overseerr"])
@respx.mock
def test_the_card_language_changes_nothing_that_is_sent(route: str):
    def ok(url: str, body) -> None:
        respx.get(url).mock(return_value=httpx.Response(200, json=body))

    if route == "arr":
        for path in ("movie", "exclusions", "tag"):
            ok(f"http://radarr.test/api/v3/{path}", [])
        for path in ("series", "importlistexclusion", "tag"):
            ok(f"http://sonarr.test/api/v3/{path}", [])
        ok("http://radarr.test/api/v3/movie/lookup/tmdb", {"tmdbId": 1, "title": "Arr title", "titleSlug": "m"})
        ok("http://sonarr.test/api/v3/series/lookup", [{"tvdbId": 222, "title": "Arr show", "titleSlug": "s"}])
        respx.post("http://radarr.test/api/v3/movie").mock(return_value=httpx.Response(201, json={"id": 5}))
        respx.post("http://sonarr.test/api/v3/series").mock(return_value=httpx.Response(201, json={"id": 6}))
        config = {"radarr": RADARR, "sonarr": SONARR}
    else:
        for path in ("media", "blocklist"):
            ok(f"http://overseerr.test/api/v1/{path}", {"pageInfo": {"results": 0}, "results": []})
        respx.post("http://overseerr.test/api/v1/request").mock(return_value=httpx.Response(201, json={"id": 9}))
        config = {"target": "overseerr", "overseerr": SeerrTarget(url="http://overseerr.test", api_key="ok")}

    english = _send_both("en-US", **config)

    assert len(english) == 2
    assert _send_both("de-DE", **config) == english
