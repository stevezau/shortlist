"""`PlexClient.read_watch_state` against a server that pages its own way.

A truncated source is the dangerous case: the watch copy removes from the target whatever the source lacks.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType

MOVIES_URL = "http://pms:32400/library/sections/1/all"


def _capped_server(total: int, cap: int, *, honours_start: bool = True):
    """``total`` watched films, at most ``cap`` a page; nothing is part-watched."""

    def answer(request: httpx.Request) -> httpx.Response:
        if "unwatched" not in request.url.params:
            return httpx.Response(200, text='<MediaContainer size="0" totalSize="0"/>')
        start = int(request.headers["X-Plex-Container-Start"]) if honours_start else 0
        rows = "".join(f'<Video ratingKey="{n + 1}" viewCount="1"/>' for n in range(start, min(total, start + cap)))
        return httpx.Response(200, text=f'<MediaContainer totalSize="{total}">{rows}</MediaContainer>')

    return answer


@respx.mock
def test_a_server_that_caps_its_pages_still_yields_every_title(mock_plex: PlexClient):
    mock_plex._server.url.return_value = MOVIES_URL
    respx.get(MOVIES_URL).mock(side_effect=_capped_server(total=450, cap=200))

    state = mock_plex.read_watch_state([("1", MediaType.MOVIE)], "TOKEN")

    assert sorted(state.items) == list(range(1, 451))
    assert state.is_complete


@respx.mock
def test_a_read_that_never_reaches_the_total_is_marked_partial(mock_plex: PlexClient):
    mock_plex._server.url.return_value = MOVIES_URL
    respx.get(MOVIES_URL).mock(side_effect=_capped_server(total=10_000, cap=2, honours_start=False))

    state = mock_plex.read_watch_state([("1", MediaType.MOVIE)], "TOKEN")

    assert state.unreadable == ("1",)


def _capped_server_without_total(total: int, cap: int):
    """`_capped_server` with no ``totalSize``: every page is short, and only an empty one marks the end."""
    paged = _capped_server(total, cap)

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=paged(request).text.replace(f' totalSize="{total}"', ""))

    return answer


@respx.mock
def test_a_short_page_without_a_total_does_not_end_the_read(mock_plex: PlexClient):
    mock_plex._server.url.return_value = MOVIES_URL
    respx.get(MOVIES_URL).mock(side_effect=_capped_server_without_total(total=450, cap=200))

    state = mock_plex.read_watch_state([("1", MediaType.MOVIE)], "TOKEN")

    assert sorted(state.items) == list(range(1, 451))
    assert state.is_complete


@respx.mock
@pytest.mark.parametrize("served", [0, 500])
def test_an_empty_page_below_the_total_is_a_partial_read(mock_plex: PlexClient, served: int):
    """The watch copy would remove from the target every title the source never served."""
    mock_plex._server.url.return_value = MOVIES_URL
    paged = _capped_server(total=900, cap=500)

    def stops(request: httpx.Request) -> httpx.Response:
        if "unwatched" in request.url.params and int(request.headers["X-Plex-Container-Start"]) >= served:
            return httpx.Response(200, text='<MediaContainer size="0" totalSize="900"/>')
        return paged(request)

    respx.get(MOVIES_URL).mock(side_effect=stops)

    state = mock_plex.read_watch_state([("1", MediaType.MOVIE)], "TOKEN")

    assert state.unreadable == ("1",)
