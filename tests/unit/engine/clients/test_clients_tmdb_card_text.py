"""`TmdbClient.card_text`: a request card's title, synopsis and poster in the owner's language."""

from __future__ import annotations

import copy
import json

import httpx
import respx

from shortlist.engine.clients.tmdb import CardText, TmdbClient
from shortlist.engine.models import MediaType
from tests.unit.engine.clients.clients_support import FIXTURES
from tests.unit.engine.picking.candidates_support import DictCache

RECORDED = {entry["path"]: entry for entry in json.loads((FIXTURES / "tmdb_card_text.json").read_text())}
SPIRITED_AWAY, TWELFTH_FAIL, MONEY_HEIST, YOUR_NAME = "/movie/129", "/movie/1163258", "/tv/71446", "/movie/372058"


def _serve(path: str, localized: dict | None = None) -> respx.Route:
    """TMDB answering the English read and the language read for one recorded title; a 404 for ``localized={}``."""
    entry = RECORDED[path]

    def reply(request: httpx.Request) -> httpx.Response:
        if "language" not in request.url.params:
            return httpx.Response(200, json=entry["english"])
        assert {k: v for k, v in request.url.params.items() if k != "api_key"} == entry["params"]
        body = entry["localized"] if localized is None else localized
        return httpx.Response(200, json=body) if body else httpx.Response(404)

    return respx.get(f"https://api.themoviedb.org/3{path}").mock(side_effect=reply)


def _card(path: str, client: TmdbClient | None = None, language: str | None = None) -> CardText | None:
    kind, tmdb_id = path.strip("/").split("/")
    media = MediaType.MOVIE if kind == "movie" else MediaType.SHOW
    return (client or TmdbClient("k")).card_text(int(tmdb_id), media, language or RECORDED[path]["language"])


def _english(path: str) -> CardText:
    data = RECORDED[path]["english"]
    return CardText(data.get("title") or data["name"], data["overview"], data["poster_path"])


@respx.mock
def test_a_translated_title_is_shown_in_the_language():
    _serve(SPIRITED_AWAY)
    localized = RECORDED[SPIRITED_AWAY]["localized"]

    assert _card(SPIRITED_AWAY) == CardText(
        "Chihiros Reise ins Zauberland", localized["overview"], localized["poster_path"]
    )


@respx.mock
def test_an_untranslated_title_is_english_in_all_three_fields():
    _serve(TWELFTH_FAIL)

    assert _card(TWELFTH_FAIL) == _english(TWELFTH_FAIL)


@respx.mock
def test_a_blank_translated_title_is_the_latin_original():
    _serve(MONEY_HEIST)
    localized = RECORDED[MONEY_HEIST]["localized"]

    assert _card(MONEY_HEIST) == CardText("La casa de papel", localized["overview"], localized["poster_path"])


@respx.mock
def test_a_region_with_no_title_takes_another_regions():
    localized = copy.deepcopy(RECORDED[YOUR_NAME]["localized"])
    france = next(t for t in localized["translations"]["translations"] if t["iso_3166_1"] == "FR")
    france["data"]["title"] = "Ton nom."  # as recorded it equals the English title, which would prove nothing
    _serve(YOUR_NAME, localized)

    card = _card(YOUR_NAME)

    assert card.title == "Ton nom."
    assert card.overview == localized["overview"]


@respx.mock
def test_a_title_made_in_the_language_keeps_its_original_name():
    """Even with no translation entry for the region."""
    localized = copy.deepcopy(RECORDED[YOUR_NAME]["localized"])
    localized["translations"]["translations"] = []
    entry = RECORDED[YOUR_NAME]

    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=localized if "language" in request.url.params else entry["english"])

    respx.get(f"https://api.themoviedb.org/3{YOUR_NAME}").mock(side_effect=reply)

    assert _card(YOUR_NAME, language="ja-JP").title == localized["original_title"] != entry["english"]["title"]


@respx.mock
def test_a_region_with_no_synopsis_takes_another_regions():
    localized = copy.deepcopy(RECORDED[MONEY_HEIST]["localized"])
    brazil, portugal = localized["translations"]["translations"][:2]
    localized["overview"] = brazil["data"]["overview"] = ""
    _serve(MONEY_HEIST, localized)

    assert _card(MONEY_HEIST).overview == portugal["data"]["overview"]


@respx.mock
def test_english_makes_no_second_read():
    route = _serve(SPIRITED_AWAY)

    assert _card(SPIRITED_AWAY, language="en-US") == _english(SPIRITED_AWAY)
    assert route.call_count == 1


@respx.mock
def test_a_second_call_is_served_from_the_cache():
    route = _serve(SPIRITED_AWAY)
    client = TmdbClient("k", cache=DictCache())

    first = _card(SPIRITED_AWAY, client)

    assert _card(SPIRITED_AWAY, client) == first
    assert route.call_count == 2  # the English read and the German one, once each


@respx.mock
def test_a_404_on_the_language_read_is_english():
    _serve(SPIRITED_AWAY, localized={})

    assert _card(SPIRITED_AWAY) == _english(SPIRITED_AWAY)


@respx.mock
def test_a_title_tmdb_no_longer_has_is_none():
    respx.get("https://api.themoviedb.org/3/movie/129").mock(return_value=httpx.Response(404))

    assert _card(SPIRITED_AWAY) is None
