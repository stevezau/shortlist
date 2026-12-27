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
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=users))

    assert PlexTvClient("tok", "").mail_contacts() == {
        555000100: MailContact("sarah@example.com"),
        555000200: MailContact(""),
        555000300: MailContact(""),
    }


@respx.mock
def test_a_share_limited_by_age_rating_is_marked():
    users = (FIXTURES / "plextv_users.xml.txt").read_text()
    limited = users.replace('filterTelevision=""', 'filterTelevision="contentRating=TV-G"')
    respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=limited))

    assert PlexTvClient("tok", "").mail_contacts()[555000100] == MailContact("sarah@example.com", rated=True)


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
