"""`watched_titles` against a server that ignores the paging headers: the walk has to end."""

from __future__ import annotations

import httpx
import respx

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType

URL = "http://pms:32400/library/sections/1/all"


@respx.mock
def test_a_read_that_never_ends_stops_at_the_page_bound_and_claims_no_coverage(mock_plex: PlexClient, monkeypatch):
    monkeypatch.setattr(PlexClient, "_EPISODE_PAGE_LIMIT", 3)
    monkeypatch.setattr(PlexClient, "_WATCHED_PAGE", 1)
    mock_plex._server.url.return_value = URL
    row = '<Video ratingKey="1" viewCount="1" lastViewedAt="1700000000"><Guid id="tmdb://1"/></Video>'
    answers = [httpx.Response(200, text=f"<MediaContainer>{row}</MediaContainer>")] * 3
    route = respx.get(URL).mock(side_effect=[*answers, AssertionError("read past the page bound")])

    read = mock_plex.watched_titles("1", MediaType.MOVIE, "TOKEN")

    assert route.call_count == 3
    assert read.covers_window is False
