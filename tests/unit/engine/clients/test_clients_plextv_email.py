"""The two plex.tv reads the missing picks email makes: addresses, and a title's watch.plex.tv page."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from shortlist.engine.clients.plextv import MailContact, PlexTvClient
from shortlist.engine.models import MediaType
from shortlist.server.services.email.message import watch_url
from tests.unit.engine.clients.clients_support import FIXTURES

MATCHES = "https://discover.provider.plex.tv/library/metadata/matches"
#: Recorded answers for a film, a show and an id nothing has.
MATCHED = json.loads((FIXTURES / "plex_discover_matches.json").read_text())


@respx.mock
def test_every_listed_account_is_returned_with_or_without_an_address():
    users = (FIXTURES / "plextv_users.xml.txt").read_text()
    home = (FIXTURES / "plextv_home_users.xml.txt").read_text()
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=users))
    respx.get("https://plex.tv/api/home/users").mock(return_value=httpx.Response(200, text=home))

    assert PlexTvClient("tok", "").mail_contacts() == {
        555000100: MailContact("sarah@example.com"),
        555000200: MailContact("", rated=True),
        555000300: MailContact(""),
    }


@respx.mock
def test_a_share_limited_by_age_rating_is_marked():
    users = (FIXTURES / "plextv_users.xml.txt").read_text()
    limited = users.replace('filterTelevision=""', 'filterTelevision="contentRating=TV-G"')
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=limited))
    respx.get("https://plex.tv/api/home/users").mock(return_value=httpx.Response(200, text="<MediaContainer/>"))

    assert PlexTvClient("tok", "").mail_contacts()[555000100] == MailContact("sarah@example.com", rated=True)


@respx.mock
@pytest.mark.parametrize(
    ("home", "rated"),
    [
        ('<MediaContainer><User id="555000100" restrictionProfile="little_kid"/></MediaContainer>', True),
        ('<MediaContainer><User id="555000100" restrictionProfile=""/></MediaContainer>', False),
        ("<MediaContainer/>", True),
        (None, True),
    ],
    ids=["set", "none", "not listed", "not readable"],
)
def test_a_managed_account_is_limited_unless_its_home_profile_is_known_to_be_none(home, rated):
    users = (FIXTURES / "plextv_users.xml.txt").read_text()
    managed = users.replace('restricted="0"', 'restricted="1"', 1)
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=managed))
    answer = httpx.Response(200, text=home) if home else httpx.Response(403)
    respx.get("https://plex.tv/api/home/users").mock(return_value=answer)

    assert PlexTvClient("tok", "").mail_contacts()[555000100].rated is rated


@respx.mock
def test_a_page_asks_a_failing_plex_tv_once():
    asked = respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(500))

    with pytest.raises(httpx.HTTPStatusError):
        PlexTvClient("tok", "").mail_contacts(attempts=1)

    assert asked.call_count == 1


@respx.mock
def test_a_page_asks_for_home_profiles_once_too():
    managed = (FIXTURES / "plextv_users.xml.txt").read_text().replace('restricted="0"', 'restricted="1"', 1)
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=managed))
    asked = respx.get("https://plex.tv/api/home/users").mock(return_value=httpx.Response(500))

    assert PlexTvClient("tok", "").mail_contacts(attempts=1)[555000100].rated

    assert asked.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    ("name", "tmdb_id", "media", "kind"),
    [("movie", 603, MediaType.MOVIE, "1"), ("show", 1396, MediaType.SHOW, "2")],
)
def test_a_slug_is_asked_for_by_tmdb_id_and_kind(name, tmdb_id, media, kind):
    body = MATCHED[name]
    route = respx.get(MATCHES).mock(return_value=httpx.Response(200, json=body))

    slug = PlexTvClient("tok", "").discover_slug(tmdb_id, media)

    assert watch_url(media.value, slug) == body["MediaContainer"]["Metadata"][0]["publicPagesURL"]
    assert dict(route.calls[0].request.url.params) == {"type": kind, "guid": f"tmdb://{tmdb_id}"}


@respx.mock
def test_no_match_and_a_slug_that_is_not_a_path_segment_are_both_none():
    bad = {"MediaContainer": {"Metadata": [{"slug": "../x?y=1"}]}}
    respx.get(MATCHES).mock(side_effect=[httpx.Response(200, json=MATCHED["unknown"]), httpx.Response(200, json=bad)])
    client = PlexTvClient("tok", "")

    assert client.discover_slug(1, MediaType.MOVIE) is None
    assert client.discover_slug(1, MediaType.MOVIE) is None
